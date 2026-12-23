import { useEffect, useRef, useState } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { getMcpServer, startMcpOAuth } from '../../api/mcp'
import { OrinProtectedSeal, useProtectedSurface } from '../../components/ProtectedSurface'

export type McpReauthInfo = {
  serverId: string
  displayName: string
  state?: string
  oauthStartUrl?: string
  reason?: string
}

export type McpReauthCardProps = {
  info: McpReauthInfo
  turnId: string
  client?: ApiClient
  pollIntervalMs?: number
  onRetryMcpTool?: (payload: { turnId: string; serverId: string; displayName: string }) => void | Promise<void>
}

export function McpReauthCard({
  info,
  turnId,
  client,
  pollIntervalMs = 2000,
  onRetryMcpTool,
}: McpReauthCardProps) {
  const protectedSurface = useProtectedSurface()
  const [phase, setPhase] = useState<'needs_auth' | 'authorizing' | 'connected' | 'retrying' | 'error'>('needs_auth')
  const [errorMessage, setErrorMessage] = useState<string | null>(null)
  const [authUrl, setAuthUrl] = useState<string | null>(null)
  const pollRef = useRef<number | null>(null)
  const apiClient = client ?? createBrowserApiClient()

  useEffect(() => {
    return () => {
      if (pollRef.current !== null) {
        window.clearInterval(pollRef.current)
        pollRef.current = null
      }
    }
  }, [])

  function stopPolling() {
    if (pollRef.current !== null) {
      window.clearInterval(pollRef.current)
      pollRef.current = null
    }
  }

  async function handleConnect() {
    setErrorMessage(null)
    setPhase('authorizing')
    try {
      const started = await startMcpOAuth(apiClient, info.serverId)
      setAuthUrl(started.authorization_url)
      try {
        window.open(started.authorization_url, '_blank', 'noopener,noreferrer')
      } catch {
        // Popup blockers or headless test environments ignore window.open; link stays visible.
      }
      stopPolling()
      const checkStatus = async () => {
        try {
          const detail = await getMcpServer(apiClient, info.serverId)
          if (detail.state === 'active') {
            stopPolling()
            setPhase('connected')
          }
        } catch {
          // Transient polling error: keep waiting until user cancels or succeeds.
        }
      }
      await checkStatus()
      pollRef.current = window.setInterval(() => {
        void checkStatus()
      }, pollIntervalMs)
    } catch {
      stopPolling()
      setPhase('error')
      setErrorMessage('Não foi possível iniciar a reconexão OAuth. Tente novamente.')
    }
  }

  async function handleRetry() {
    if (!onRetryMcpTool || phase !== 'connected') return
    setPhase('retrying')
    setErrorMessage(null)
    try {
      await onRetryMcpTool({
        turnId,
        serverId: info.serverId,
        displayName: info.displayName,
      })
    } catch {
      setPhase('connected')
      setErrorMessage('Não foi possível reenviar a ação. Tente novamente.')
    }
  }

  return (
    <section
      className="approval-card mcp-reauth-card"
      data-testid="mcp-reauth-card"
      data-server-id={info.serverId}
      data-phase={phase}
      aria-label={`Reconectar ${info.displayName}`}
      {...protectedSurface}
    >
      <header className="approval-card__header">
        <span className="approval-card__glyph" aria-hidden="true">⇄</span>
        <div>
          <strong>Conexão necessária · {info.displayName}</strong>
          <p>
            {phase === 'connected'
              ? `${info.displayName} reconectado. Você já pode tentar novamente a ação anterior.`
              : info.reason || `A autorização de ${info.displayName} expirou ou precisa ser renovada.`}
          </p>
        </div>
        <OrinProtectedSeal />
      </header>

      <div className="approval-card__form">
        {authUrl && phase === 'authorizing' && (
          <p className="text-xs text-[var(--text-muted)]">
            Aguardando autorização no navegador.{' '}
            <a href={authUrl} target="_blank" rel="noopener noreferrer" className="underline">
              Abrir link de conexão
            </a>
          </p>
        )}
        {errorMessage && (
          <p role="alert" className="text-xs text-[var(--danger)]">
            {errorMessage}
          </p>
        )}
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            className="btn-primary"
            onClick={() => void handleConnect()}
            disabled={phase === 'authorizing' || phase === 'retrying'}
          >
            {phase === 'authorizing'
              ? `Conectando ${info.displayName}...`
              : `Conectar ${info.displayName}`}
          </button>
          <button
            type="button"
            className="btn-secondary"
            onClick={() => void handleRetry()}
            disabled={phase !== 'connected' || !onRetryMcpTool}
          >
            {phase === 'retrying' ? 'Tentando novamente...' : 'Tentar novamente'}
          </button>
        </div>
      </div>
    </section>
  )
}
