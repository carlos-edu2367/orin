import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FocusEvent as ReactFocusEvent,
  type KeyboardEvent as ReactKeyboardEvent,
} from 'react'
import { createStreamTicket } from '../../api/auth'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { ApiError } from '../../api/errors'
import {
  ORIN_PC_MAX_VIEWERS,
  getOrinPcStatus,
  orinPcScreenUrl,
  type OrinPcResolution,
  type OrinPcStatus,
} from '../../api/orinPc'
import { useI18n } from '../../i18n'

export const PC_SCREEN_BACKOFF_BASE_MS = 500
export const PC_SCREEN_BACKOFF_MAX_MS = 8000
export const PC_SCREEN_MAX_PRECONNECT_RUNNING_FAILURES = 3

export type PcScreenConnectionState =
  | 'idle'
  | 'connecting'
  | 'connected'
  | 'reconnecting'
  | 'pc_stopped'
  | 'not_installed'
  | 'unauthorized'
  | 'too_many_viewers'
  | 'error'

export type PcScreenEventListener = (event: Event) => void

export type PcScreenRfbLike = {
  scaleViewport: boolean
  resizeSession: boolean
  focusOnClick: boolean
  clipViewport?: boolean
  dragViewport?: boolean
  viewOnly?: boolean
  disconnect: () => void
  focus?: (options?: { preventScroll?: boolean }) => void
  blur?: () => void
  addEventListener: (type: string, listener: PcScreenEventListener) => void
  removeEventListener: (type: string, listener: PcScreenEventListener) => void
}

export type PcScreenRfbFactoryHelpers = {
  onCloseCode: (code: number) => void
}

export type PcScreenRfbFactory = (
  target: HTMLElement,
  url: string,
  helpers: PcScreenRfbFactoryHelpers,
) => PcScreenRfbLike | Promise<PcScreenRfbLike>

export type PcScreenProps = {
  client?: ApiClient
  active?: boolean
  resolution?: OrinPcResolution
  className?: string
  standalone?: boolean
  showStatusPill?: boolean
  rfbFactory?: PcScreenRfbFactory
  onStatusChange?: (status: PcScreenConnectionState) => void
  onFocusChange?: (focused: boolean) => void
}

export function computeReconnectDelayMs(attempt: number): number {
  const safeAttempt = Math.max(0, Math.trunc(attempt))
  return Math.min(PC_SCREEN_BACKOFF_MAX_MS, PC_SCREEN_BACKOFF_BASE_MS * 2 ** safeAttempt)
}

export function stateFromCloseCode(code: number | null | undefined): PcScreenConnectionState | null {
  if (code === 4401 || code === 4403) return 'unauthorized'
  if (code === 4404) return 'not_installed'
  if (code === 4409) return 'pc_stopped'
  if (code === 4429) return 'too_many_viewers'
  return null
}

export function stateFromOrinPcStatus(status: OrinPcStatus): PcScreenConnectionState | null {
  if (!status.available) {
    return status.state === 'not_installed' ? 'not_installed' : 'error'
  }
  if (
    status.state === 'not_installed'
    || status.state === 'installing'
    || status.state === 'uninstalling'
  ) {
    return 'not_installed'
  }
  if (
    status.state === 'stopped'
    || status.state === 'stopping'
    || status.state === 'starting'
  ) {
    return 'pc_stopped'
  }
  if (status.state === 'error') {
    return 'error'
  }
  if (status.state === 'running' && status.viewers >= ORIN_PC_MAX_VIEWERS) {
    return 'too_many_viewers'
  }
  return null
}

async function defaultRfbFactory(
  target: HTMLElement,
  url: string,
  helpers: PcScreenRfbFactoryHelpers,
): Promise<PcScreenRfbLike> {
  const mod = await import('@novnc/novnc')
  const RFB = mod.default
  const ws = new WebSocket(url)
  ws.addEventListener('close', (event) => {
    if (typeof event.code === 'number') {
      helpers.onCloseCode(event.code)
    }
  })
  return new RFB(target, ws, { shared: true })
}

function statusMessageKey(state: PcScreenConnectionState) {
  switch (state) {
    case 'connecting':
      return 'orinPc.screen.connecting' as const
    case 'connected':
      return 'orinPc.screen.connected' as const
    case 'reconnecting':
      return 'orinPc.screen.reconnecting' as const
    case 'pc_stopped':
      return 'orinPc.screen.pcStopped' as const
    case 'not_installed':
      return 'orinPc.screen.notInstalled' as const
    case 'unauthorized':
      return 'orinPc.screen.unauthorized' as const
    case 'too_many_viewers':
      return 'orinPc.screen.tooManyViewers' as const
    case 'error':
    case 'idle':
    default:
      return 'orinPc.screen.error' as const
  }
}

export function PcScreen({
  client,
  active = true,
  resolution = 'fit',
  className,
  standalone = false,
  showStatusPill = false,
  rfbFactory,
  onStatusChange,
  onFocusChange,
}: PcScreenProps) {
  const { t } = useI18n()
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const hostRef = useRef<HTMLDivElement | null>(null)
  const stageRef = useRef<HTMLDivElement | null>(null)
  const rfbRef = useRef<PcScreenRfbLike | null>(null)
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const attemptRef = useRef(0)
  const preConnectRunningFailuresRef = useRef(0)
  const pcKeyboardCapturedRef = useRef(false)
  const resolutionRef = useRef<OrinPcResolution>(resolution)
  const factoryRef = useRef<PcScreenRfbFactory>(rfbFactory ?? defaultRfbFactory)
  const onStatusChangeRef = useRef(onStatusChange)
  const onFocusChangeRef = useRef(onFocusChange)

  const [connectionState, setConnectionState] = useState<PcScreenConnectionState>(
    active ? 'connecting' : 'idle',
  )
  const [focused, setFocused] = useState(false)
  const [retryNonce, setRetryNonce] = useState(0)

  useEffect(() => {
    resolutionRef.current = resolution
    if (rfbRef.current) {
      rfbRef.current.resizeSession = resolution === 'fit'
    }
  }, [resolution])

  useEffect(() => {
    factoryRef.current = rfbFactory ?? defaultRfbFactory
  }, [rfbFactory])

  useEffect(() => {
    onStatusChangeRef.current = onStatusChange
  }, [onStatusChange])

  useEffect(() => {
    onFocusChangeRef.current = onFocusChange
  }, [onFocusChange])

  const notifyDesktopKeyboardCapture = useCallback((captured: boolean) => {
    if (pcKeyboardCapturedRef.current === captured) return
    pcKeyboardCapturedRef.current = captured
    try {
      void window.orinDesktop?.setPcKeyboardCapture?.(captured)
    } catch {
      // Ignore desktop bridge failures in non-Electron or stubbed environments.
    }
  }, [])

  useEffect(() => {
    if (!active) {
      notifyDesktopKeyboardCapture(false)
    }
  }, [active, notifyDesktopKeyboardCapture])

  useEffect(() => {
    return () => {
      notifyDesktopKeyboardCapture(false)
    }
  }, [notifyDesktopKeyboardCapture])

  const updateState = useCallback((next: PcScreenConnectionState) => {
    setConnectionState(next)
    onStatusChangeRef.current?.(next)
  }, [])

  const triggerReconnectNow = useCallback(() => {
    attemptRef.current = 0
    preConnectRunningFailuresRef.current = 0
    setRetryNonce((value) => value + 1)
  }, [])

  useEffect(() => {
    const clearReconnectTimer = () => {
      if (reconnectTimerRef.current !== null) {
        clearTimeout(reconnectTimerRef.current)
        reconnectTimerRef.current = null
      }
    }

    const teardownRfb = () => {
      const current = rfbRef.current
      rfbRef.current = null
      if (current) {
        try {
          current.disconnect()
        } catch {
          // Ignore disconnect errors when tearing down a closed session.
        }
      }
      if (hostRef.current) {
        hostRef.current.replaceChildren()
      }
    }

    if (!active) {
      clearReconnectTimer()
      teardownRfb()
      onStatusChangeRef.current?.('idle')
      return
    }

    let disposed = false
    let cleanupCurrentListeners: (() => void) | null = null
    let statusProbeController: AbortController | null = null

    const abortStatusProbe = () => {
      if (statusProbeController) {
        statusProbeController.abort()
        statusProbeController = null
      }
    }

    const scheduleReconnect = () => {
      if (disposed) return
      clearReconnectTimer()
      const delay = computeReconnectDelayMs(attemptRef.current)
      attemptRef.current += 1
      updateState('reconnecting')
      reconnectTimerRef.current = setTimeout(() => {
        reconnectTimerRef.current = null
        if (!disposed) {
          void connectOnce(true)
        }
      }, delay)
    }

    const probeAfterAbnormalPreConnectClose = async () => {
      abortStatusProbe()
      const controller = new AbortController()
      statusProbeController = controller
      try {
        const status = await getOrinPcStatus(apiClient, controller.signal)
        if (disposed || controller.signal.aborted) return
        const mapped = stateFromOrinPcStatus(status)
        if (mapped !== null) {
          preConnectRunningFailuresRef.current = 0
          updateState(mapped)
          return
        }
        preConnectRunningFailuresRef.current += 1
        if (preConnectRunningFailuresRef.current >= PC_SCREEN_MAX_PRECONNECT_RUNNING_FAILURES) {
          updateState('unauthorized')
          return
        }
        scheduleReconnect()
      } catch (caught) {
        if (disposed || controller.signal.aborted) return
        if (caught instanceof ApiError && (caught.status === 401 || caught.status === 403)) {
          preConnectRunningFailuresRef.current = 0
          updateState('unauthorized')
          return
        }
        scheduleReconnect()
      } finally {
        if (statusProbeController === controller) {
          statusProbeController = null
        }
      }
    }

    const connectOnce = async (isReconnect: boolean) => {
      if (disposed) return
      clearReconnectTimer()
      abortStatusProbe()
      cleanupCurrentListeners?.()
      cleanupCurrentListeners = null
      teardownRfb()

      const target = hostRef.current
      if (!target) return

      updateState(isReconnect ? 'reconnecting' : 'connecting')

      let ticket: string
      try {
        const result = await createStreamTicket(apiClient, 'ws.orin_pc')
        ticket = result.ticket
      } catch (caught) {
        if (disposed) return
        if (caught instanceof ApiError && (caught.status === 401 || caught.status === 403)) {
          preConnectRunningFailuresRef.current = 0
          updateState('unauthorized')
          return
        }
        scheduleReconnect()
        return
      }

      if (disposed) return

      const url = orinPcScreenUrl(ticket)
      let lastCloseCode: number | null = null
      let didConnect = false
      let rfb: PcScreenRfbLike

      try {
        rfb = await factoryRef.current(target, url, {
          onCloseCode: (code) => {
            lastCloseCode = code
          },
        })
      } catch {
        if (disposed) return
        scheduleReconnect()
        return
      }

      if (disposed) {
        try {
          rfb.disconnect()
        } catch {
          // Ignore teardown errors after disposal.
        }
        return
      }

      // MVP invariant: scale viewport to container, resize remote session only in "fit" mode,
      // focus on click, and never bridge the remote clipboard to the host clipboard.
      rfb.scaleViewport = true
      rfb.resizeSession = resolutionRef.current === 'fit'
      rfb.focusOnClick = true
      rfbRef.current = rfb

      const onConnect: PcScreenEventListener = () => {
        if (disposed || rfbRef.current !== rfb) return
        didConnect = true
        attemptRef.current = 0
        preConnectRunningFailuresRef.current = 0
        updateState('connected')
      }

      const onDisconnect: PcScreenEventListener = (event) => {
        if (disposed || rfbRef.current !== rfb) return
        cleanupCurrentListeners?.()
        cleanupCurrentListeners = null
        rfbRef.current = null

        const customDetail = (event as CustomEvent<{ clean?: boolean; code?: number }> | undefined)?.detail
        const detailCode = typeof customDetail?.code === 'number' ? customDetail.code : null
        const resolvedCode = detailCode ?? lastCloseCode
        const terminalState = stateFromCloseCode(resolvedCode)
        if (terminalState) {
          preConnectRunningFailuresRef.current = 0
          updateState(terminalState)
          return
        }
        if (!didConnect && resolvedCode === 1006) {
          void probeAfterAbnormalPreConnectClose()
          return
        }
        scheduleReconnect()
      }

      // Explicitly swallow server clipboard events so nothing touches the Windows clipboard.
      const onClipboard: PcScreenEventListener = () => undefined

      rfb.addEventListener('connect', onConnect)
      rfb.addEventListener('disconnect', onDisconnect)
      rfb.addEventListener('clipboard', onClipboard)

      cleanupCurrentListeners = () => {
        rfb.removeEventListener('connect', onConnect)
        rfb.removeEventListener('disconnect', onDisconnect)
        rfb.removeEventListener('clipboard', onClipboard)
      }
    }

    attemptRef.current = 0
    preConnectRunningFailuresRef.current = 0
    void connectOnce(false)

    return () => {
      disposed = true
      clearReconnectTimer()
      abortStatusProbe()
      cleanupCurrentListeners?.()
      cleanupCurrentListeners = null
      teardownRfb()
    }
  }, [active, apiClient, retryNonce, updateState])

  const handleFocusCapture = (event: ReactFocusEvent<HTMLDivElement>) => {
    if (!focused && stageRef.current?.contains(event.target)) {
      setFocused(true)
      notifyDesktopKeyboardCapture(true)
      onFocusChangeRef.current?.(true)
    }
  }

  const handleBlurCapture = (event: ReactFocusEvent<HTMLDivElement>) => {
    const nextTarget = event.relatedTarget as Node | null
    if (!nextTarget || !stageRef.current?.contains(nextTarget)) {
      setFocused(false)
      notifyDesktopKeyboardCapture(false)
      onFocusChangeRef.current?.(false)
    }
  }

  const handleStageKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    // Keep keyboard input isolated to the Linux desktop while the screen surface has focus.
    event.stopPropagation()
  }

  const handleStageKeyUp = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    event.stopPropagation()
  }

  const handleStagePointerDown = () => {
    if (rfbRef.current && typeof rfbRef.current.focus === 'function') {
      rfbRef.current.focus({ preventScroll: true })
    } else {
      stageRef.current?.focus({ preventScroll: true })
    }
  }

  const effectiveState: PcScreenConnectionState = active ? connectionState : 'idle'
  const showOverlay = active && effectiveState !== 'connected'
  const canManualRetry =
    effectiveState === 'pc_stopped'
    || effectiveState === 'not_installed'
    || effectiveState === 'unauthorized'
    || effectiveState === 'too_many_viewers'
    || effectiveState === 'error'
  const showSpinner = effectiveState === 'connecting' || effectiveState === 'reconnecting'

  const rootClassName = [
    'orin-pc-screen',
    standalone ? 'orin-pc-screen--standalone' : '',
    focused ? 'is-focused' : '',
    effectiveState === 'connected' ? 'is-connected' : '',
    className ?? '',
  ]
    .filter(Boolean)
    .join(' ')

  return (
    <div
      ref={stageRef}
      tabIndex={0}
      role="region"
      aria-label={t('orinPc.screen.ariaLabel')}
      data-testid="orin-pc-screen"
      data-connection-state={effectiveState}
      data-orin-pc-keyboard-capture="true"
      className={rootClassName}
      onFocusCapture={handleFocusCapture}
      onBlurCapture={handleBlurCapture}
      onKeyDown={handleStageKeyDown}
      onKeyUp={handleStageKeyUp}
      onPointerDown={handleStagePointerDown}
    >
      <div
        ref={hostRef}
        className="orin-pc-screen__viewport"
        data-testid="orin-pc-screen-viewport"
      />

      {(showStatusPill || standalone) && (
        <div
          className={`orin-pc-screen__pill orin-glass-pill orin-pc-screen__pill--${effectiveState}`}
          data-testid="orin-pc-screen-status-pill"
          role="status"
          aria-live="polite"
        >
          <span className="orin-pc-screen__pill-dot" aria-hidden="true" />
          <span>{t(statusMessageKey(effectiveState))}</span>
          {focused && effectiveState === 'connected' && (
            <span className="orin-pc-screen__pill-kbd">{t('orinPc.screen.keyboardCaptured')}</span>
          )}
        </div>
      )}

      {showOverlay && (
        <div
          className="orin-pc-screen__overlay"
          data-testid="orin-pc-screen-overlay"
          role="status"
          aria-live="polite"
        >
          <div className="orin-pc-screen__overlay-card">
            {showSpinner && <span className="orin-pc-screen__spinner" aria-hidden="true" />}
            <p className="orin-pc-screen__overlay-text">{t(statusMessageKey(effectiveState))}</p>
            {canManualRetry && (
              <button
                type="button"
                className="orin-pc-btn orin-pc-btn--secondary"
                data-testid="orin-pc-screen-retry"
                onClick={triggerReconnectNow}
              >
                {t('orinPc.screen.retry')}
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
