import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import type { ApiClient } from '../../api/client'
import type { BrowserSessionBootstrap } from '../../api/browserSession'
import {
  cancelCliSetupLogin,
  installCliProvider,
  pollCliSetupLogin,
  startCliSetupLogin,
} from '../../api/providers'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import type { ProviderActionState } from './useProviderState'
import './cliSetup.css'

const POLL_INTERVAL_MS = 2000

function safeOpenUrl(url: string): void {
  try {
    if (typeof window !== 'undefined' && typeof window.open === 'function') {
      window.open(url, '_blank', 'noopener,noreferrer')
    }
  } catch {
    // Fallback link is rendered inline
  }
}

export function AnthropicSetup({
  client,
  mode,
  enabled,
  apiKey,
  baseUrl,
  action,
  canRevoke,
  bootstrap,
  connection,
  onModeChange,
  onTest,
  onSave,
  onRevoke,
  onApiKeyChange,
  onBaseUrlChange,
  onEnabledChange,
}: {
  client?: ApiClient
  mode: 'local' | 'cloud'
  enabled: boolean
  apiKey: string
  baseUrl: string
  action: ProviderActionState
  canRevoke: boolean
  bootstrap: BrowserSessionBootstrap
  connection: { connected: boolean; models: number | null } | null
  onModeChange: (mode: 'local' | 'cloud') => void
  onTest: () => void
  onSave: (event: FormEvent<HTMLFormElement>) => void
  onRevoke: () => void
  onApiKeyChange: (value: string) => void
  onBaseUrlChange: (value: string) => void
  onEnabledChange: (value: boolean) => void
}) {
  const protectedSurface = useProtectedSurface()
  const cloud = mode === 'cloud'
  const unavailable = bootstrap.status === 'missing_csrf'

  const [cliPhase, setCliPhase] = useState<'idle' | 'installing' | 'starting_login' | 'waiting_browser'>('idle')
  const [cliSessionId, setCliSessionId] = useState<string | null>(null)
  const [cliAuthUrl, setCliAuthUrl] = useState<string | null>(null)
  const [cliFeedback, setCliFeedback] = useState<{ ok: boolean; message: string } | null>(null)
  const pollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const mountedRef = useRef(true)

  const clearPoll = useCallback(() => {
    if (pollTimerRef.current !== null) {
      clearTimeout(pollTimerRef.current)
      pollTimerRef.current = null
    }
  }, [])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      clearPoll()
    }
  }, [clearPoll])

  const schedulePoll = useCallback(
    (apiClient: ApiClient, sessionId: string) => {
      clearPoll()
      const runTick = () => {
        pollTimerRef.current = setTimeout(() => {
          void (async () => {
            try {
              const res = await pollCliSetupLogin(apiClient, 'claude-cli', sessionId)
              if (!mountedRef.current) return
              if (res.state === 'completed' || res.authenticated) {
                setCliPhase('idle')
                setCliSessionId(null)
                setCliAuthUrl(null)
                setCliFeedback({
                  ok: true,
                  message: res.status.email
                    ? `Conta Claude conectada (${res.status.email}).`
                    : 'Conta Claude conectada e pronta para usar.',
                })
                return
              }
              if (res.state === 'failed' || res.state === 'expired' || res.state === 'cancelled') {
                setCliPhase('idle')
                setCliSessionId(null)
                if (res.state !== 'cancelled') {
                  setCliFeedback({ ok: false, message: 'Não foi possível concluir o login do Claude. Tente novamente.' })
                }
                return
              }
              if (res.auth_url) setCliAuthUrl(res.auth_url)
              runTick()
            } catch {
              if (!mountedRef.current) return
              setCliPhase('idle')
              setCliSessionId(null)
              setCliFeedback({ ok: false, message: 'Não foi possível verificar o login do Claude agora.' })
            }
          })()
        }, POLL_INTERVAL_MS)
      }
      runTick()
    },
    [clearPoll],
  )

  const handleStartClaudeLogin = useCallback(async () => {
    if (!client) return
    clearPoll()
    setCliPhase('starting_login')
    setCliFeedback(null)
    try {
      const res = await startCliSetupLogin(client, 'claude-cli')
      if (!mountedRef.current) return
      if (res.auth_url) {
        setCliAuthUrl(res.auth_url)
        safeOpenUrl(res.auth_url)
      }
      if (res.state === 'completed' || res.authenticated || res.status.authenticated) {
        setCliPhase('idle')
        setCliFeedback({ ok: true, message: 'Conta Claude conectada e pronta para usar.' })
        return
      }
      setCliSessionId(res.session_id)
      setCliPhase('waiting_browser')
      if (res.session_id) schedulePoll(client, res.session_id)
    } catch {
      if (!mountedRef.current) return
      setCliPhase('idle')
      setCliFeedback({ ok: false, message: 'Não foi possível iniciar o login guiado do Claude.' })
    }
  }, [clearPoll, client, schedulePoll])

  const handleInstallClaude = useCallback(async () => {
    if (!client) return
    setCliPhase('installing')
    setCliFeedback(null)
    try {
      const res = await installCliProvider(client, 'claude-cli')
      if (!mountedRef.current) return
      if (res.ok && (res.detected_after || res.already_installed || res.status.installed)) {
        if (res.status.authenticated && res.status.supported) {
          setCliPhase('idle')
          setCliFeedback({ ok: true, message: 'Claude instalado e pronto para usar.' })
        } else {
          await handleStartClaudeLogin()
        }
        return
      }
      setCliPhase('idle')
      setCliFeedback({
        ok: false,
        message:
          res.error_code === 'npm_not_found'
            ? 'Instale o Node.js neste computador para habilitar a instalação automática.'
            : 'Não foi possível instalar o Claude CLI automaticamente agora.',
      })
    } catch {
      if (!mountedRef.current) return
      setCliPhase('idle')
      setCliFeedback({ ok: false, message: 'Não foi possível instalar o Claude CLI agora.' })
    }
  }, [client, handleStartClaudeLogin])

  const handleCancelClaudeLogin = useCallback(async () => {
    clearPoll()
    const currentId = cliSessionId
    setCliPhase('idle')
    setCliSessionId(null)
    setCliAuthUrl(null)
    if (client && currentId) {
      try {
        await cancelCliSetupLogin(client, 'claude-cli', currentId)
      } catch {
        // Ignore cancel errors
      }
    }
  }, [clearPoll, cliSessionId, client])

  return (
    <form className="ollama-flow" onSubmit={onSave} {...protectedSurface}>
      <section className="ollama-flow__overview">
        <div className="ollama-flow__overview-copy">
          <p className="ollama-flow__kicker">CONEXÃO ANTHROPIC</p>
          <h3>Assinatura Claude Code (CLI Local) ou Cloud API</h3>
          <p>
            Use os limites de sessão da sua assinatura Claude (Pro/Max/Team) via <code>claude -p</code> autenticado
            localmente (<code>claude auth login</code>) compartilhando 100% do harness do Orin, ou conecte uma chave de
            API do Anthropic Console.
          </p>
        </div>
        <span className="ollama-flow__status" role="status">
          {cloud ? 'Anthropic Cloud' : 'Assinatura CLI Local'}
        </span>
      </section>
      <section className="ollama-flow__connection" aria-labelledby="anthropic-connection-title">
        <div className="ollama-flow__section-heading">
          <div>
            <p className="ollama-flow__kicker">ENDPOINT E ACESSO</p>
            <h3 id="anthropic-connection-title">Configuração de conexão</h3>
          </div>
          <span>{cloud ? 'URL + chave de API' : 'Sem chave obrigatória'}</span>
        </div>
        <div className="ollama-flow__mode-field">
          <span className="ollama-flow__field-label">Ambiente</span>
          <div className="ollama-flow__modes" role="radiogroup" aria-label="Modo da Anthropic">
            <button
              type="button"
              role="radio"
              aria-checked={!cloud}
              className={!cloud ? 'chip is-selected' : 'chip'}
              onClick={() => onModeChange('local')}
            >
              Assinatura Claude Code (CLI Local)
            </button>
            <button
              type="button"
              role="radio"
              aria-checked={cloud}
              className={cloud ? 'chip is-selected' : 'chip'}
              onClick={() => onModeChange('cloud')}
            >
              Cloud (Chave de API)
            </button>
          </div>
        </div>

        {!cloud && client && (
          <div className="codex-setup__notice" data-testid="anthropic-guided-cli-bar">
            <strong>Conexão guiada da assinatura Claude</strong>
            <p>Instale o Claude CLI ou entre na sua conta pelo navegador sem precisar abrir o terminal.</p>
            <div className="quick-setup__actions">
              <button
                type="button"
                className="button button--secondary"
                data-testid="anthropic-guided-install-btn"
                disabled={cliPhase !== 'idle' || unavailable}
                onClick={() => void handleInstallClaude()}
              >
                {cliPhase === 'installing' ? 'Instalando…' : 'Instalar e conectar'}
              </button>
              <button
                type="button"
                className="button button--secondary"
                data-testid="anthropic-guided-login-btn"
                disabled={cliPhase !== 'idle' || unavailable}
                onClick={() => void handleStartClaudeLogin()}
              >
                {cliPhase === 'starting_login' ? 'Abrindo login…' : 'Entrar na minha conta'}
              </button>
            </div>
            {cliPhase === 'waiting_browser' && (
              <div className="cli-setup-card__progress" role="status">
                <span className="cli-setup-card__spinner" aria-hidden="true" />
                <span>Aguardando você concluir o login no navegador…</span>
                {cliAuthUrl && (
                  <a
                    className="quick-setup__ext-link"
                    href={cliAuthUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    Abrir página de login
                  </a>
                )}
                <button
                  type="button"
                  className="cli-setup-card__subtle-btn"
                  onClick={() => void handleCancelClaudeLogin()}
                >
                  Cancelar
                </button>
              </div>
            )}
            {cliFeedback && (
              <p
                className={cliFeedback.ok ? 'omniroute-step__success' : 'provider-panel__error'}
                role={cliFeedback.ok ? 'status' : 'alert'}
              >
                {cliFeedback.message}
              </p>
            )}
          </div>
        )}

        <div className="ollama-flow__fields">
          <div className="ollama-flow__field">
            <label htmlFor="anthropic-base-url">URL do servidor</label>
            <input
              id="anthropic-base-url"
              type="url"
              value={baseUrl}
              onChange={(event) => onBaseUrlChange(event.target.value)}
            />
            <small>
              {cloud
                ? 'Endpoint oficial da API da Anthropic.'
                : 'Endereço local da bridge Claude Code CLI (iniciado automaticamente com claude -p).'}
            </small>
          </div>
          <div className="ollama-flow__field">
            <label htmlFor="anthropic-api-key">Chave de API</label>
            <input
              id="anthropic-api-key"
              type="password"
              autoComplete="off"
              value={apiKey}
              onChange={(event) => onApiKeyChange(event.target.value)}
              placeholder={cloud ? 'sk-ant-...' : 'Opcional na Assinatura CLI Local (usa OAuth do claude auth login)'}
            />
            <small>
              {cloud
                ? 'A chave é write-only e nunca é reexibida depois de salva.'
                : 'Deixe em branco para usar a sessão autenticada do Claude Code CLI.'}
            </small>
          </div>
        </div>
        <div className="ollama-flow__footer">
          <label className="provider-panel__toggle">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(event) => onEnabledChange(event.target.checked)}
            />
            <span>
              <strong>Disponibilizar para os agentes</strong>
              <small>Permite selecionar este provider em novas conversas.</small>
            </span>
          </label>
          <div className="ollama-flow__actions">
            <button
              type="button"
              className="button button--secondary"
              disabled={action.pending || unavailable}
              onClick={onTest}
            >
              {action.kind === 'test' ? 'Testando conexão…' : 'Testar conexão'}
            </button>
            <button
              type="submit"
              className="button button--primary"
              disabled={action.pending || unavailable || (cloud && !apiKey)}
            >
              {action.kind === 'configure' ? 'Salvando…' : 'Salvar'}
            </button>
            <button
              type="button"
              className="button button--secondary button--danger"
              disabled={action.pending || !canRevoke || unavailable}
              onClick={onRevoke}
            >
              Revogar acesso
            </button>
          </div>
        </div>
      </section>
      {connection?.connected && (
        <p className="omniroute-step__success" role="status">
          Conexão pronta{connection.models === null ? '' : ` · ${connection.models} modelos disponíveis`}.
        </p>
      )}
    </form>
  )
}
