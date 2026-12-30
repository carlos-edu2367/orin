import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { readBrowserSessionBootstrap, type BrowserSessionBootstrap } from '../../api/browserSession'
import {
  cancelCliSetupLogin,
  getCodexCliStatus,
  installCliProvider,
  pollCliSetupLogin,
  startCliSetupLogin,
  type CodexCliStatus,
} from '../../api/providers'
import type { ProviderActionState } from './useProviderState'
import './cliSetup.css'

export type CodexSetupProps = {
  client?: ApiClient
  enabled?: boolean
  action?: ProviderActionState
  canRevoke?: boolean
  bootstrap?: BrowserSessionBootstrap
  initialStatus?: CodexCliStatus
  onSave?: (event: FormEvent<HTMLFormElement>) => void
  onRevoke?: () => void
  onEnabledChange?: (value: boolean) => void
}

const DEFAULT_ACTION: ProviderActionState = {
  pending: false,
  error: null,
  kind: null,
}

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

export function CodexSetup({
  client: providedClient,
  enabled: providedEnabled,
  action = DEFAULT_ACTION,
  canRevoke = false,
  bootstrap: providedBootstrap,
  initialStatus,
  onSave,
  onRevoke,
  onEnabledChange,
}: CodexSetupProps) {
  const client = useMemo(
    () => providedClient ?? createBrowserApiClient(),
    [providedClient],
  )
  const bootstrap: BrowserSessionBootstrap = useMemo(() => {
    if (providedBootstrap) return providedBootstrap
    return typeof document === 'undefined'
      ? { status: 'missing_csrf' as const }
      : readBrowserSessionBootstrap(document)
  }, [providedBootstrap])

  const [internalEnabled, setInternalEnabled] = useState(true)
  const enabled = providedEnabled ?? internalEnabled
  const [status, setStatus] = useState<CodexCliStatus | null>(initialStatus ?? null)
  const [checking, setChecking] = useState<boolean>(initialStatus === undefined)
  const [checkError, setCheckError] = useState<string | null>(null)
  const [guidedPhase, setGuidedPhase] = useState<'idle' | 'installing' | 'starting_login' | 'waiting_browser'>('idle')
  const [loginSessionId, setLoginSessionId] = useState<string | null>(null)
  const [loginAuthUrl, setLoginAuthUrl] = useState<string | null>(null)
  const [guidedError, setGuidedError] = useState<string | null>(null)
  const activeAbortRef = useRef<AbortController | null>(null)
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

  const checkStatus = useCallback(async () => {
    activeAbortRef.current?.abort()
    const controller = new AbortController()
    activeAbortRef.current = controller
    setChecking(true)
    setCheckError(null)
    try {
      const next = await getCodexCliStatus(client, controller.signal)
      if (controller.signal.aborted) return
      setStatus(next)
    } catch (error) {
      if (
        controller.signal.aborted ||
        (error instanceof DOMException && error.name === 'AbortError')
      ) {
        return
      }
      setCheckError('Não foi possível verificar o status do Codex CLI local.')
    } finally {
      if (!controller.signal.aborted) {
        setChecking(false)
      }
    }
  }, [client])

  useEffect(() => {
    if (initialStatus !== undefined) return
    const controller = new AbortController()
    activeAbortRef.current = controller
    getCodexCliStatus(client, controller.signal)
      .then((next) => {
        if (controller.signal.aborted) return
        setStatus(next)
        setCheckError(null)
      })
      .catch((error: unknown) => {
        if (
          controller.signal.aborted ||
          (error instanceof DOMException && error.name === 'AbortError')
        ) {
          return
        }
        setCheckError('Não foi possível verificar o status do Codex CLI local.')
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setChecking(false)
        }
      })
    return () => {
      controller.abort()
    }
  }, [client, initialStatus])

  const schedulePoll = useCallback(
    (sessionId: string) => {
      clearPoll()
      const runTick = () => {
        pollTimerRef.current = setTimeout(() => {
          void (async () => {
            try {
              const res = await pollCliSetupLogin(client, 'openai-codex', sessionId)
              if (!mountedRef.current) return
              setStatus({
                installed: res.status.installed,
                version: res.status.version,
                supported: res.status.supported,
                authenticated: res.status.authenticated,
                email: res.status.email,
                login_command: res.status.login_command,
              })
              if (res.state === 'completed' || res.authenticated) {
                setGuidedPhase('idle')
                setLoginSessionId(null)
                setLoginAuthUrl(null)
                setGuidedError(null)
                return
              }
              if (res.state === 'failed' || res.state === 'expired' || res.state === 'cancelled') {
                setGuidedPhase('idle')
                setLoginSessionId(null)
                if (res.state !== 'cancelled') {
                  setGuidedError('Não foi possível concluir o login agora. Tente novamente.')
                }
                return
              }
              if (res.auth_url) setLoginAuthUrl(res.auth_url)
              runTick()
            } catch {
              if (!mountedRef.current) return
              setGuidedPhase('idle')
              setLoginSessionId(null)
              setGuidedError('Não foi possível verificar o login no momento.')
            }
          })()
        }, POLL_INTERVAL_MS)
      }
      runTick()
    },
    [clearPoll, client],
  )

  const handleGuidedLogin = useCallback(async () => {
    clearPoll()
    setGuidedPhase('starting_login')
    setGuidedError(null)
    try {
      const res = await startCliSetupLogin(client, 'openai-codex')
      if (!mountedRef.current) return
      setStatus({
        installed: res.status.installed,
        version: res.status.version,
        supported: res.status.supported,
        authenticated: res.status.authenticated,
        email: res.status.email,
        login_command: res.status.login_command,
      })
      if (res.auth_url) {
        setLoginAuthUrl(res.auth_url)
        safeOpenUrl(res.auth_url)
      }
      if (res.state === 'completed' || res.authenticated || res.status.authenticated) {
        setGuidedPhase('idle')
        return
      }
      setLoginSessionId(res.session_id)
      setGuidedPhase('waiting_browser')
      if (res.session_id) {
        schedulePoll(res.session_id)
      }
    } catch {
      if (!mountedRef.current) return
      setGuidedPhase('idle')
      setGuidedError('Não foi possível iniciar o login guiado. Você pode tentar novamente ou usar o comando no terminal.')
    }
  }, [clearPoll, client, schedulePoll])

  const handleGuidedInstall = useCallback(async () => {
    setGuidedPhase('installing')
    setGuidedError(null)
    try {
      const res = await installCliProvider(client, 'openai-codex')
      if (!mountedRef.current) return
      setStatus({
        installed: res.status.installed,
        version: res.status.version,
        supported: res.status.supported,
        authenticated: res.status.authenticated,
        email: res.status.email,
        login_command: res.status.login_command,
      })
      if (res.ok && (res.detected_after || res.already_installed || res.status.installed)) {
        if (res.status.authenticated && res.status.supported) {
          setGuidedPhase('idle')
        } else {
          await handleGuidedLogin()
        }
        return
      }
      setGuidedPhase('idle')
      setGuidedError(
        res.error_code === 'npm_not_found'
          ? 'Instale o Node.js neste computador para habilitar a instalação automática.'
          : 'Não foi possível instalar automaticamente agora. Tente novamente ou use o comando manual.',
      )
    } catch {
      if (!mountedRef.current) return
      setGuidedPhase('idle')
      setGuidedError('Não foi possível instalar automaticamente agora.')
    }
  }, [client, handleGuidedLogin])

  const handleCancelGuidedLogin = useCallback(async () => {
    clearPoll()
    const currentId = loginSessionId
    setGuidedPhase('idle')
    setLoginSessionId(null)
    setLoginAuthUrl(null)
    if (currentId) {
      try {
        await cancelCliSetupLogin(client, 'openai-codex', currentId)
      } catch {
        // Ignore cancel errors
      }
    }
  }, [clearPoll, client, loginSessionId])

  const unavailable = bootstrap.status === 'missing_csrf'
  const isReady = Boolean(
    status && status.installed && status.supported && status.authenticated,
  )
  const isSaving = action.pending && action.kind === 'configure'
  const guidedBusy = guidedPhase === 'installing' || guidedPhase === 'starting_login'

  function handleEnabledChange(value: boolean) {
    if (providedEnabled === undefined) {
      setInternalEnabled(value)
    }
    onEnabledChange?.(value)
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    if (onSave) {
      onSave(event)
      return
    }
    event.preventDefault()
  }

  function statusBadgeLabel(): string {
    if (checking && !status) return 'Verificando…'
    if (checkError && !status) return 'Indisponível'
    if (!status || !status.installed) return 'CLI não encontrado'
    if (!status.supported) return 'Atualização necessária'
    if (!status.authenticated) return 'Login pendente'
    return 'Pronto'
  }

  return (
    <form className="ollama-flow codex-setup" onSubmit={handleSubmit}>
      <section className="ollama-flow__overview">
        <div className="ollama-flow__overview-copy">
          <p className="ollama-flow__kicker">ASSINATURA CHATGPT / CODEX</p>
          <h3>OpenAI Codex (Assinatura)</h3>
          <p>
            Usa sua assinatura ChatGPT/Codex via o Codex CLI oficial instalado nesta máquina. Sujeito aos limites do seu plano ChatGPT.
          </p>
        </div>
        <span className="ollama-flow__status" role="status">
          {statusBadgeLabel()}
        </span>
      </section>

      <section className="ollama-flow__connection" aria-labelledby="codex-connection-title">
        <div className="ollama-flow__section-heading">
          <div>
            <p className="ollama-flow__kicker">DIAGNÓSTICO LOCAL</p>
            <h3 id="codex-connection-title">Status do Codex CLI</h3>
          </div>
          <span>Sem chave de API</span>
        </div>

        <div className="ollama-flow__fields">
          {checkError && (
            <div className="provider-panel__error" role="alert">
              <strong>{checkError}</strong>
            </div>
          )}

          {guidedError && (
            <div className="provider-panel__error" role="alert">
              <strong>{guidedError}</strong>
            </div>
          )}

          {status && !status.installed && (
            <div className="codex-setup__notice" role="status">
              <strong>Instale o Codex CLI</strong>
              <p>
                Clique em instalar abaixo ou execute <code>npm install -g @openai/codex</code> (versão mínima &gt;= 0.167.0).
              </p>
              <div className="quick-setup__actions">
                <button
                  type="button"
                  className="button button--primary"
                  data-testid="codex-guided-install-btn"
                  disabled={guidedBusy || unavailable}
                  onClick={() => void handleGuidedInstall()}
                >
                  {guidedPhase === 'installing' ? 'Instalando…' : 'Instalar e conectar'}
                </button>
              </div>
            </div>
          )}

          {status && status.installed && !status.supported && (
            <div className="codex-setup__notice" role="status">
              <strong>Versão incompatível detectada ({status.version ?? 'desconhecida'})</strong>
              <p>
                É necessário atualizar o Codex CLI para a versão &gt;= 0.167.0 (ex.: <code>npm update -g @openai/codex</code>) para usar o isolamento seguro do Orin.
              </p>
              <div className="quick-setup__actions">
                <button
                  type="button"
                  className="button button--primary"
                  data-testid="codex-guided-install-btn"
                  disabled={guidedBusy || unavailable}
                  onClick={() => void handleGuidedInstall()}
                >
                  {guidedPhase === 'installing' ? 'Atualizando…' : 'Instalar e conectar'}
                </button>
              </div>
            </div>
          )}

          {status && status.installed && status.supported && !status.authenticated && (
            <div className="codex-setup__notice" role="status">
              <strong>Autenticação pendente no Codex CLI</strong>
              <p>
                Clique em entrar abaixo ou execute <code>{status.login_command || 'codex login'}</code> no terminal e clique em &ldquo;Verificar novamente&rdquo;.
              </p>
              <div className="quick-setup__actions">
                <button
                  type="button"
                  className="button button--primary"
                  data-testid="codex-guided-login-btn"
                  disabled={guidedBusy || guidedPhase === 'waiting_browser' || unavailable}
                  onClick={() => void handleGuidedLogin()}
                >
                  {guidedPhase === 'starting_login' ? 'Abrindo login…' : 'Entrar na minha conta'}
                </button>
              </div>
            </div>
          )}

          {guidedPhase === 'waiting_browser' && (
            <div className="cli-setup-card__progress" role="status">
              <span className="cli-setup-card__spinner" aria-hidden="true" />
              <span>Aguardando você concluir o login no navegador…</span>
              {loginAuthUrl && (
                <a
                  className="quick-setup__ext-link"
                  href={loginAuthUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  Abrir página de login
                </a>
              )}
              <button
                type="button"
                className="cli-setup-card__subtle-btn"
                onClick={() => void handleCancelGuidedLogin()}
              >
                Cancelar
              </button>
            </div>
          )}

          {isReady && status && (
            <div className="omniroute-step__success" role="status">
              Codex CLI <code>v{status.version}</code> detectado e autenticado
              {status.email ? ` (${status.email})` : ''}.
            </div>
          )}
        </div>

        <div className="ollama-flow__footer">
          <label className="provider-panel__toggle">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(event) => handleEnabledChange(event.target.checked)}
            />
            <span>
              <strong>Disponibilizar para os agentes</strong>
              <small>Permite selecionar os modelos da sua assinatura Codex nas conversas.</small>
            </span>
          </label>

          <div className="ollama-flow__actions">
            <button
              type="button"
              className="button button--secondary"
              disabled={checking || action.pending}
              onClick={() => void checkStatus()}
            >
              {checking ? 'Verificando…' : 'Verificar novamente'}
            </button>
            <button
              type="submit"
              className="button button--primary"
              disabled={action.pending || checking || unavailable || !isReady}
            >
              {isSaving ? 'Salvando…' : 'Salvar e ativar'}
            </button>
            <button
              type="button"
              className="button button--secondary button--danger"
              disabled={action.pending || !canRevoke || unavailable}
              onClick={onRevoke}
            >
              Desativar
            </button>
          </div>
        </div>
      </section>
    </form>
  )
}
