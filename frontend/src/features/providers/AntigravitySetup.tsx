import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { readBrowserSessionBootstrap, type BrowserSessionBootstrap } from '../../api/browserSession'
import {
  cancelCliSetupLogin,
  completeCliSetupLogin,
  getAntigravityCliStatus,
  startCliSetupLogin,
  type AntigravityCliStatus,
} from '../../api/providers'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import type { ProviderActionState } from './useProviderState'
import './cliSetup.css'

export type AntigravitySetupProps = {
  client?: ApiClient
  enabled?: boolean
  riskAcknowledged?: boolean
  action?: ProviderActionState
  canRevoke?: boolean
  bootstrap?: BrowserSessionBootstrap
  initialStatus?: AntigravityCliStatus
  onSave?: (event: FormEvent<HTMLFormElement>) => void
  onRevoke?: () => void
  onEnabledChange?: (value: boolean) => void
  onRiskAcknowledgedChange?: (value: boolean) => void
}

const DEFAULT_ACTION: ProviderActionState = {
  pending: false,
  error: null,
  kind: null,
}

const ANTIGRAVITY_DOWNLOAD_URL = 'https://antigravity.google'

function safeOpenUrl(url: string): void {
  try {
    if (typeof window !== 'undefined' && typeof window.open === 'function') {
      window.open(url, '_blank', 'noopener,noreferrer')
    }
  } catch {
    // Fallback link is rendered inline
  }
}

export function AntigravitySetup({
  client: providedClient,
  enabled: providedEnabled,
  riskAcknowledged: providedRiskAcknowledged,
  action = DEFAULT_ACTION,
  canRevoke = false,
  bootstrap: providedBootstrap,
  initialStatus,
  onSave,
  onRevoke,
  onEnabledChange,
  onRiskAcknowledgedChange,
}: AntigravitySetupProps) {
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
  const protectedSurface = useProtectedSurface()

  const [internalEnabled, setInternalEnabled] = useState(true)
  const enabled = providedEnabled ?? internalEnabled
  const [internalRiskAcknowledged, setInternalRiskAcknowledged] = useState(false)
  const riskAcknowledged = providedRiskAcknowledged ?? internalRiskAcknowledged
  const [status, setStatus] = useState<AntigravityCliStatus | null>(initialStatus ?? null)
  const [checking, setChecking] = useState<boolean>(initialStatus === undefined)
  const [checkError, setCheckError] = useState<string | null>(null)
  const [loginPhase, setLoginPhase] = useState<'idle' | 'starting' | 'waiting_code' | 'completing'>('idle')
  const [loginSessionId, setLoginSessionId] = useState<string | null>(null)
  const [loginAuthUrl, setLoginAuthUrl] = useState<string | null>(null)
  const [loginCode, setLoginCode] = useState('')
  const [loginError, setLoginError] = useState<string | null>(null)
  const activeAbortRef = useRef<AbortController | null>(null)

  const checkStatus = useCallback(async () => {
    activeAbortRef.current?.abort()
    const controller = new AbortController()
    activeAbortRef.current = controller
    setChecking(true)
    setCheckError(null)
    try {
      const next = await getAntigravityCliStatus(client, controller.signal)
      if (controller.signal.aborted) return
      setStatus(next)
    } catch (error) {
      if (
        controller.signal.aborted ||
        (error instanceof DOMException && error.name === 'AbortError')
      ) {
        return
      }
      setCheckError('Não foi possível verificar o status do Antigravity CLI local.')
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
    getAntigravityCliStatus(client, controller.signal)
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
        setCheckError('Não foi possível verificar o status do Antigravity CLI local.')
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

  async function handleStartGuidedLogin() {
    setLoginPhase('starting')
    setLoginError(null)
    try {
      const res = await startCliSetupLogin(client, 'google-antigravity')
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
        setLoginPhase('idle')
        return
      }
      setLoginSessionId(res.session_id)
      setLoginCode('')
      setLoginPhase('waiting_code')
    } catch {
      setLoginPhase('idle')
      setLoginError('Não foi possível iniciar o login guiado agora. Tente novamente.')
    }
  }

  async function handleCompleteGuidedLogin() {
    const cleaned = loginCode.trim()
    if (!cleaned || !loginSessionId) {
      setLoginError('Cole o código exibido no navegador para concluir.')
      return
    }
    setLoginPhase('completing')
    setLoginError(null)
    try {
      const res = await completeCliSetupLogin(client, 'google-antigravity', loginSessionId, cleaned)
      setStatus({
        installed: res.status.installed,
        version: res.status.version,
        supported: res.status.supported,
        authenticated: res.status.authenticated,
        email: res.status.email,
        login_command: res.status.login_command,
      })
      if (res.state === 'completed' || res.authenticated || res.status.authenticated) {
        setLoginPhase('idle')
        setLoginSessionId(null)
        setLoginAuthUrl(null)
        setLoginCode('')
      } else {
        setLoginPhase('waiting_code')
        setLoginError('Não foi possível confirmar o código. Confira e tente novamente.')
      }
    } catch {
      setLoginPhase('waiting_code')
      setLoginError('Não foi possível confirmar o código agora. Tente novamente.')
    }
  }

  async function handleCancelGuidedLogin() {
    const currentId = loginSessionId
    setLoginPhase('idle')
    setLoginSessionId(null)
    setLoginAuthUrl(null)
    setLoginCode('')
    setLoginError(null)
    if (currentId) {
      try {
        await cancelCliSetupLogin(client, 'google-antigravity', currentId)
      } catch {
        // Ignore cancel errors
      }
    }
  }

  const unavailable = bootstrap.status === 'missing_csrf'
  const isReady = Boolean(
    status && status.installed && status.supported && status.authenticated,
  )
  const isSaving = action.pending && action.kind === 'configure'
  const canSubmit = !action.pending && !checking && !unavailable && isReady && riskAcknowledged

  function handleEnabledChange(value: boolean) {
    if (providedEnabled === undefined) {
      setInternalEnabled(value)
    }
    onEnabledChange?.(value)
  }

  function handleRiskAcknowledgedChange(value: boolean) {
    if (providedRiskAcknowledged === undefined) {
      setInternalRiskAcknowledged(value)
    }
    onRiskAcknowledgedChange?.(value)
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    if (!canSubmit) {
      event.preventDefault()
      return
    }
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
    <form className="ollama-flow codex-setup antigravity-setup" onSubmit={handleSubmit}>
      <section className="ollama-flow__overview">
        <div className="ollama-flow__overview-copy">
          <p className="ollama-flow__kicker">ASSINATURA GOOGLE ANTIGRAVITY</p>
          <h3>Google Antigravity (Assinatura)</h3>
          <p>
            Usa sua conta Google Antigravity via o Antigravity CLI (<code>agy</code>) instalado nesta máquina. Sujeito aos limites e Termos de Uso da Google.
          </p>
        </div>
        <span className="ollama-flow__status" role="status">
          {statusBadgeLabel()}
        </span>
      </section>

      <section className="ollama-flow__connection" aria-labelledby="antigravity-connection-title">
        <div className="ollama-flow__section-heading">
          <div>
            <p className="ollama-flow__kicker">DIAGNÓSTICO LOCAL</p>
            <h3 id="antigravity-connection-title">Status do Antigravity CLI</h3>
          </div>
          <span>Sem chave de API</span>
        </div>

        <div className="ollama-flow__fields">
          {checkError && (
            <div className="provider-panel__error" role="alert">
              <strong>{checkError}</strong>
            </div>
          )}

          {loginError && (
            <div className="provider-panel__error" role="alert">
              <strong>{loginError}</strong>
            </div>
          )}

          {status && !status.installed && (
            <div className="codex-setup__notice" role="status">
              <strong>Instale o Antigravity CLI</strong>
              <p>
                Baixe e instale o Google Antigravity (<code>agy</code>) na versão mínima &gt;= 1.1.1 em{' '}
                <a href={ANTIGRAVITY_DOWNLOAD_URL} target="_blank" rel="noreferrer">
                  antigravity.google
                </a>{' '}
                e clique em &ldquo;Verificar novamente&rdquo;.
              </p>
              <div className="quick-setup__actions">
                <button
                  type="button"
                  className="button button--primary"
                  data-testid="antigravity-guided-download-btn"
                  onClick={() => safeOpenUrl(ANTIGRAVITY_DOWNLOAD_URL)}
                >
                  Baixar e conectar
                </button>
              </div>
            </div>
          )}

          {status && status.installed && !status.supported && (
            <div className="codex-setup__notice" role="status">
              <strong>Versão incompatível detectada ({status.version ?? 'desconhecida'})</strong>
              <p>
                É necessário atualizar o Antigravity CLI (<code>agy</code>) para a versão &gt;= 1.1.1 para usar o isolamento seguro de ferramentas do Orin.
              </p>
            </div>
          )}

          {status && status.installed && status.supported && !status.authenticated && (
            <div className="codex-setup__notice" role="status">
              <strong>Autenticação pendente no Antigravity CLI</strong>
              <p>
                Clique em entrar abaixo ou abra <code>{status.login_command || 'agy'}</code> uma vez no terminal e entre com sua conta Google; depois clique em &ldquo;Verificar novamente&rdquo;.
              </p>
              <div className="quick-setup__actions">
                <button
                  type="button"
                  className="button button--primary"
                  data-testid="antigravity-guided-login-btn"
                  disabled={loginPhase !== 'idle' || unavailable}
                  onClick={() => void handleStartGuidedLogin()}
                >
                  {loginPhase === 'starting' ? 'Abrindo login…' : 'Entrar na minha conta'}
                </button>
              </div>
            </div>
          )}

          {(loginPhase === 'waiting_code' || loginPhase === 'completing') && (
            <div className="cli-setup-card__code-box" {...protectedSurface}>
              <label className="quick-setup__label" htmlFor="antigravity-guided-code-input">
                Cole o código exibido no navegador
              </label>
              {loginAuthUrl && (
                <div>
                  <a
                    className="quick-setup__ext-link"
                    href={loginAuthUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    Abrir página de login
                  </a>
                </div>
              )}
              <div className="quick-setup__key-row">
                <input
                  id="antigravity-guided-code-input"
                  type="text"
                  className="quick-setup__input"
                  autoComplete="off"
                  value={loginCode}
                  placeholder="Cole o código ou link de retorno aqui"
                  onChange={(event) => setLoginCode(event.target.value)}
                />
                <button
                  type="button"
                  className="button button--primary"
                  disabled={loginPhase === 'completing'}
                  onClick={() => void handleCompleteGuidedLogin()}
                >
                  {loginPhase === 'completing' ? 'Confirmando…' : 'Confirmar código'}
                </button>
                <button
                  type="button"
                  className="button button--secondary"
                  disabled={loginPhase === 'completing'}
                  onClick={() => void handleCancelGuidedLogin()}
                >
                  Cancelar
                </button>
              </div>
            </div>
          )}

          {isReady && status && (
            <div className="omniroute-step__success" role="status">
              Antigravity CLI <code>v{status.version}</code> detectado e autenticado
              {status.email ? ` (${status.email})` : ''}.
            </div>
          )}

          <div
            className="antigravity-setup__risk-warning"
            role="note"
            aria-label="Aviso de Termos de Uso do Google Antigravity"
          >
            <strong>Aviso importante sobre os Termos de Uso da Google</strong>
            <p>
              O FAQ oficial do Google Antigravity estabelece expressamente:
            </p>
            <blockquote>
              <p>
                &ldquo;Wrapping agy inside third-party coding agents or applications, or automating account rotation, is not supported under consumer plans.&rdquo;
              </p>
              <p>
                &ldquo;Using third-party software, tools, or services to access Antigravity is a violation of our Terms of Service.&rdquo;
              </p>
            </blockquote>
            <p>
              Ao utilizar o Antigravity CLI integrado ao Orin, <strong>sua conta Google pode ser restringida ou suspensa</strong> pela Google. Consulte o FAQ oficial em{' '}
              <a
                href="https://antigravity.google/docs/faq/"
                target="_blank"
                rel="noreferrer"
              >
                https://antigravity.google/docs/faq/
              </a>
              .
            </p>
            <label className="provider-panel__toggle">
              <input
                type="checkbox"
                checked={riskAcknowledged}
                onChange={(event) => handleRiskAcknowledgedChange(event.target.checked)}
              />
              <span>
                <strong>
                  Estou ciente do aviso do FAQ oficial, entendo que minha conta Google pode ser restringida e assumo o risco de ativar o Antigravity CLI.
                </strong>
              </span>
            </label>
          </div>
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
              <small>Permite selecionar os modelos do Antigravity CLI nas conversas.</small>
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
              disabled={!canSubmit}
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
