import { useCallback, useEffect, useState, type FormEvent } from 'react'
import type { ApiClient } from '../../api/client'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import {
  accountKindLabel,
  accountStatusLabel,
  completeCliAccountLogin,
  createCliAccount,
  deleteCliAccount,
  getCliAccountsOverview,
  getPrimaryQuotaGroup,
  refreshCliAccountQuotas,
  startCliAccountLogin,
  testCliAccount,
  updateCliAccount,
  updateCliAccountRouting,
  type CliAccount,
  type CliAccountKind,
  type CliAccountLoginStart,
  type CliAccountsOverview,
  type SshFallbackRoute,
} from '../../api/cliAccounts'
import './CliAccountsPanel.css'

export type CliAccountsPanelProps = {
  client: ApiClient
  provider?: string
  disabled?: boolean
}

type FallbackDraft = {
  label: string
  ssh_host: string
  ssh_port: string
}

function statusPillClass(status: CliAccount['status']): string {
  if (status === 'active') return 'cli-accounts-panel__pill cli-accounts-panel__pill--ok'
  if (status === 'cooldown') return 'cli-accounts-panel__pill cli-accounts-panel__pill--warn'
  return 'cli-accounts-panel__pill cli-accounts-panel__pill--danger'
}

export function CliAccountsPanel({
  client,
  provider = 'google-antigravity',
  disabled = false,
}: CliAccountsPanelProps) {
  const [overview, setOverview] = useState<CliAccountsOverview | null>(null)
  const [loading, setLoading] = useState(true)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [showAddForm, setShowAddForm] = useState(false)
  const [label, setLabel] = useState('')
  const [accountKind, setAccountKind] = useState<CliAccountKind>('local_isolated')
  const [proxyUrl, setProxyUrl] = useState('')
  const [sshHost, setSshHost] = useState('')
  const [sshUser, setSshUser] = useState('')
  const [sshPort, setSshPort] = useState('')
  const [remoteHome, setRemoteHome] = useState('~/.orin-cli-accounts/antigravity')
  const [remoteBinary, setRemoteBinary] = useState('agy')
  const [fallbackRoutes, setFallbackRoutes] = useState<FallbackDraft[]>([])

  const [loginAccountId, setLoginAccountId] = useState<string | null>(null)
  const [loginSession, setLoginSession] = useState<CliAccountLoginStart | null>(null)
  const [loginCode, setLoginCode] = useState('')
  const loginGuard = useProtectedSurface()

  const reload = useCallback(async () => {
    setLoading(true)
    try {
      const next = await getCliAccountsOverview(client, provider)
      setOverview(next)
      setError(null)
    } catch {
      // Tolerate unmocked routes in isolated unit tests of parent screens.
      setOverview(null)
    } finally {
      setLoading(false)
    }
  }, [client, provider])

  useEffect(() => {
    const controller = new AbortController()
    void getCliAccountsOverview(client, provider, { signal: controller.signal })
      .then((next) => {
        if (!controller.signal.aborted) {
          setOverview(next)
          setError(null)
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setOverview(null)
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setLoading(false)
        }
      })
    return () => {
      controller.abort()
    }
  }, [client, provider])

  const hasLocalDefault = Boolean(
    overview?.accounts.some((acc) => acc.account_kind === 'local_default'),
  )

  const resetForm = () => {
    setLabel('')
    setAccountKind(hasLocalDefault ? 'local_isolated' : 'local_default')
    setProxyUrl('')
    setSshHost('')
    setSshUser('')
    setSshPort('')
    setRemoteHome('~/.orin-cli-accounts/antigravity')
    setRemoteBinary('agy')
    setFallbackRoutes([])
  }

  const handleCreate = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!label.trim()) return
    setBusyId('create')
    setError(null)
    setNotice(null)
    try {
      const config: Record<string, unknown> = {}
      if (accountKind === 'ssh_remote') {
        config.ssh_host = sshHost.trim()
        if (sshUser.trim()) config.ssh_user = sshUser.trim()
        if (sshPort.trim()) config.ssh_port = Number(sshPort.trim())
        config.remote_home = remoteHome.trim() || '~/.orin-cli-accounts/antigravity'
        config.remote_binary = remoteBinary.trim() || 'agy'
        const validFallbacks: SshFallbackRoute[] = fallbackRoutes
          .filter((item) => item.ssh_host.trim().length > 0)
          .map((item, idx) => ({
            name: `fallback-${idx + 1}`,
            label: item.label.trim() || item.ssh_host.trim(),
            ssh_host: item.ssh_host.trim(),
            ssh_port: item.ssh_port.trim() ? Number(item.ssh_port.trim()) : null,
          }))
        if (validFallbacks.length > 0) {
          config.fallback_routes = validFallbacks
        }
      }

      const created = await createCliAccount(client, provider, {
        label: label.trim(),
        account_kind: accountKind,
        proxy_url: accountKind === 'local_isolated' && proxyUrl.trim() ? proxyUrl.trim() : null,
        config,
      })
      setShowAddForm(false)
      resetForm()
      setNotice(`Conta "${created.label}" adicionada.`)
      await reload()
    } catch {
      setError('Não foi possível adicionar a conta. Verifique os campos informados.')
    } finally {
      setBusyId(null)
    }
  }

  const handleTest = async (account: CliAccount) => {
    setBusyId(account.id)
    setError(null)
    setNotice(null)
    try {
      const res = await testCliAccount(client, provider, account.id)
      setNotice(
        res.result.authenticated
          ? `Conta "${account.label}" autenticada${res.result.email ? ` (${res.result.email})` : ''}.`
          : `Conta "${account.label}": ${res.result.error ?? 'autenticação pendente'}.`,
      )
      await reload()
    } catch {
      setError(`Não foi possível testar a conta "${account.label}".`)
    } finally {
      setBusyId(null)
    }
  }

  const handleStartLogin = async (account: CliAccount) => {
    setBusyId(account.id)
    setError(null)
    setNotice(null)
    try {
      const session = await startCliAccountLogin(client, provider, account.id)
      setLoginAccountId(account.id)
      setLoginSession(session)
      setLoginCode('')
    } catch {
      setError(`Não foi possível iniciar o login OAuth para "${account.label}".`)
    } finally {
      setBusyId(null)
    }
  }

  const handleCompleteLogin = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!loginAccountId || !loginSession || !loginCode.trim()) return
    setBusyId(loginAccountId)
    setError(null)
    setNotice(null)
    try {
      const res = await completeCliAccountLogin(client, provider, loginAccountId, {
        session_id: loginSession.session_id,
        code_or_url: loginCode.trim(),
      })
      setLoginAccountId(null)
      setLoginSession(null)
      setLoginCode('')
      setNotice(
        res.email
          ? `Login concluído para ${res.email}.`
          : 'Login concluído com sucesso.',
      )
      await reload()
    } catch {
      setError('Não foi possível concluir o login. Gere um novo link se o código expirou.')
    } finally {
      setBusyId(null)
    }
  }

  const handleToggleEnabled = async (account: CliAccount) => {
    setBusyId(account.id)
    setError(null)
    try {
      await updateCliAccount(client, provider, account.id, { enabled: !account.enabled })
      await reload()
    } catch {
      setError('Não foi possível atualizar o status da conta.')
    } finally {
      setBusyId(null)
    }
  }

  const handleSetPrimary = async (account: CliAccount) => {
    setBusyId(account.id)
    setError(null)
    try {
      const next = await updateCliAccountRouting(client, provider, {
        scope: 'global',
        primary_account_id: account.id,
      })
      setOverview(next)
      setNotice(`"${account.label}" definida como conta principal no modo automático.`)
    } catch {
      setError('Não foi possível definir a conta principal.')
    } finally {
      setBusyId(null)
    }
  }

  const handleDelete = async (account: CliAccount) => {
    setBusyId(account.id)
    setError(null)
    setNotice(null)
    try {
      await deleteCliAccount(client, provider, account.id)
      if (loginAccountId === account.id) {
        setLoginAccountId(null)
        setLoginSession(null)
      }
      setNotice(`Conta "${account.label}" removida.`)
      await reload()
    } catch {
      setError('Não foi possível remover a conta.')
    } finally {
      setBusyId(null)
    }
  }

  const handleRefreshAll = async () => {
    setRefreshing(true)
    setError(null)
    try {
      const next = await refreshCliAccountQuotas(client, provider)
      setOverview(next)
      setNotice('Cotas e status de todas as contas atualizados.')
    } catch {
      setError('Não foi possível atualizar as cotas das contas.')
    } finally {
      setRefreshing(false)
    }
  }

  const handleRoutingPatch = async (patch: Parameters<typeof updateCliAccountRouting>[2]) => {
    setBusyId('routing')
    setError(null)
    try {
      const next = await updateCliAccountRouting(client, provider, {
        scope: 'global',
        ...patch,
      })
      setOverview(next)
    } catch {
      setError('Não foi possível salvar as preferências de roteamento.')
    } finally {
      setBusyId(null)
    }
  }

  if (loading && !overview) {
    return null
  }

  if (!overview) {
    return null
  }

  return (
    <section
      className="cli-accounts-panel"
      aria-label="Múltiplas contas do Google Antigravity"
      data-testid="cli-accounts-panel"
    >
      <div className="cli-accounts-panel__head">
        <div>
          <p className="eyebrow">MULTI-CONTA CLI</p>
          <h3>Contas e failover automático</h3>
          <p className="cli-accounts-panel__lead">
            Adicione contas locais isoladas (com proxy opcional) ou remotas via SSH (VPS) mantendo sua conta local atual intacta. Com 2 ou mais contas ativas, o seletor rápido aparece direto na barra do chat sem perder o contexto da conversa.
          </p>
        </div>
        <div className="cli-accounts-panel__head-actions">
          {overview.accounts.length > 0 && (
            <button
              type="button"
              className="button button--secondary"
              disabled={disabled || refreshing || busyId !== null}
              onClick={() => void handleRefreshAll()}
            >
              {refreshing ? 'Atualizando…' : 'Atualizar cotas'}
            </button>
          )}
          <button
            type="button"
            className="button button--primary"
            data-testid="cli-accounts-add-toggle"
            disabled={disabled || busyId !== null}
            onClick={() => {
              if (!showAddForm) {
                setAccountKind(hasLocalDefault ? 'local_isolated' : 'local_default')
              }
              setShowAddForm((prev) => !prev)
            }}
          >
            {showAddForm ? 'Cancelar' : 'Adicionar conta'}
          </button>
        </div>
      </div>

      {showAddForm && (
        <form
          className="cli-accounts-panel__form"
          data-testid="cli-accounts-create-form"
          onSubmit={(event) => void handleCreate(event)}
        >
          <h4>Nova conta Antigravity</h4>
          <div className="cli-accounts-panel__grid">
            <label className="cli-accounts-panel__field">
              <span>Nome da conta</span>
              <input
                required
                value={label}
                onChange={(event) => setLabel(event.target.value)}
                placeholder="Ex.: Conta 2 (VPS)"
                data-testid="cli-account-label-input"
              />
            </label>
            <label className="cli-accounts-panel__field">
              <span>Tipo de conexão</span>
              <select
                value={accountKind}
                onChange={(event) => setAccountKind(event.target.value as CliAccountKind)}
                data-testid="cli-account-kind-select"
              >
                <option value="local_default" disabled={hasLocalDefault}>
                  Local padrão (conta atual deste PC)
                </option>
                <option value="local_isolated">
                  Local isolada (perfil separado + proxy opcional)
                </option>
                <option value="ssh_remote">
                  Remota via SSH (VPS + rotas reserva)
                </option>
              </select>
            </label>
          </div>

          {accountKind === 'local_isolated' && (
            <label className="cli-accounts-panel__field">
              <span>Proxy opcional (http:// ou socks5://)</span>
              <input
                value={proxyUrl}
                onChange={(event) => setProxyUrl(event.target.value)}
                placeholder="Ex.: socks5://127.0.0.1:1080"
                data-testid="cli-account-proxy-input"
              />
            </label>
          )}

          {accountKind === 'ssh_remote' && (
            <>
              <div className="cli-accounts-panel__grid">
                <label className="cli-accounts-panel__field">
                  <span>Host ou alias SSH</span>
                  <input
                    required
                    value={sshHost}
                    onChange={(event) => setSshHost(event.target.value)}
                    placeholder="Ex.: vps-principal ou 203.0.113.10"
                    data-testid="cli-account-ssh-host-input"
                  />
                </label>
                <label className="cli-accounts-panel__field">
                  <span>Usuário SSH (opcional)</span>
                  <input
                    value={sshUser}
                    onChange={(event) => setSshUser(event.target.value)}
                    placeholder="Ex.: ubuntu"
                  />
                </label>
                <label className="cli-accounts-panel__field">
                  <span>Porta SSH (opcional)</span>
                  <input
                    type="number"
                    min={1}
                    max={65535}
                    value={sshPort}
                    onChange={(event) => setSshPort(event.target.value)}
                    placeholder="22"
                  />
                </label>
                <label className="cli-accounts-panel__field">
                  <span>Pasta isolada na VPS</span>
                  <input
                    value={remoteHome}
                    onChange={(event) => setRemoteHome(event.target.value)}
                  />
                </label>
                <label className="cli-accounts-panel__field">
                  <span>Binário remoto do agy</span>
                  <input
                    value={remoteBinary}
                    onChange={(event) => setRemoteBinary(event.target.value)}
                  />
                </label>
              </div>

              <div className="cli-accounts-panel__fallback-list">
                <div className="cli-accounts-panel__card-top">
                  <span className="cli-accounts-panel__lead">
                    Rotas SSH reserva (opcional — ex.: ponte via segunda VPS ou Tailscale)
                  </span>
                  <button
                    type="button"
                    className="button button--secondary"
                    disabled={fallbackRoutes.length >= 5}
                    onClick={() =>
                      setFallbackRoutes((prev) => [...prev, { label: '', ssh_host: '', ssh_port: '' }])
                    }
                  >
                    Adicionar rota reserva
                  </button>
                </div>
                {fallbackRoutes.map((route, index) => (
                  <div key={index} className="cli-accounts-panel__fallback-row">
                    <input
                      value={route.label}
                      placeholder="Rótulo (ex.: Ponte VPS 2)"
                      onChange={(event) =>
                        setFallbackRoutes((prev) =>
                          prev.map((item, idx) =>
                            idx === index ? { ...item, label: event.target.value } : item,
                          ),
                        )
                      }
                    />
                    <input
                      value={route.ssh_host}
                      placeholder="Host/alias SSH reserva"
                      onChange={(event) =>
                        setFallbackRoutes((prev) =>
                          prev.map((item, idx) =>
                            idx === index ? { ...item, ssh_host: event.target.value } : item,
                          ),
                        )
                      }
                    />
                    <input
                      type="number"
                      min={1}
                      max={65535}
                      value={route.ssh_port}
                      placeholder="Porta"
                      onChange={(event) =>
                        setFallbackRoutes((prev) =>
                          prev.map((item, idx) =>
                            idx === index ? { ...item, ssh_port: event.target.value } : item,
                          ),
                        )
                      }
                    />
                    <button
                      type="button"
                      className="button button--secondary"
                      onClick={() =>
                        setFallbackRoutes((prev) => prev.filter((_, idx) => idx !== index))
                      }
                    >
                      Remover
                    </button>
                  </div>
                ))}
              </div>
            </>
          )}

          <div className="cli-accounts-panel__card-actions">
            <button
              type="submit"
              className="button button--primary"
              data-testid="cli-accounts-create-submit"
              disabled={disabled || busyId !== null || !label.trim() || (accountKind === 'ssh_remote' && !sshHost.trim())}
            >
              {busyId === 'create' ? 'Salvando…' : 'Salvar conta'}
            </button>
          </div>
        </form>
      )}

      {overview.accounts.length === 0 ? (
        <div className="cli-accounts-panel__empty">
          Nenhuma conta adicional cadastrada ainda. O Orin continuará usando sua conta local padrão normalmente.
        </div>
      ) : (
        <div className="cli-accounts-panel__list">
          {overview.accounts.map((acc) => {
            const quota = getPrimaryQuotaGroup(acc)
            const isPrimary = overview.routing.primary_account_id === acc.id
            const isActiveLogin = loginAccountId === acc.id && loginSession !== null
            const isBusy = busyId === acc.id

            return (
              <article
                key={acc.id}
                className={`cli-accounts-panel__card${acc.enabled ? '' : ' is-disabled'}`}
                data-testid={`cli-account-card-${acc.id}`}
              >
                <div className="cli-accounts-panel__card-top">
                  <div className="cli-accounts-panel__card-identity">
                    <span className="cli-accounts-panel__card-name">{acc.label}</span>
                    <span className="cli-accounts-panel__pill">
                      {accountKindLabel(acc.account_kind)}
                    </span>
                    <span className={statusPillClass(acc.status)}>
                      {accountStatusLabel(acc.status)}
                    </span>
                    {isPrimary && (
                      <span className="cli-accounts-panel__pill cli-accounts-panel__pill--primary">
                        Principal
                      </span>
                    )}
                  </div>

                  <div className="cli-accounts-panel__card-actions">
                    <button
                      type="button"
                      className="button button--secondary"
                      disabled={disabled || isBusy}
                      onClick={() => void handleTest(acc)}
                    >
                      {isBusy ? 'Verificando…' : 'Testar'}
                    </button>
                    {acc.account_kind !== 'local_default' && (
                      <button
                        type="button"
                        className="button button--secondary"
                        data-testid={`cli-account-login-btn-${acc.id}`}
                        disabled={disabled || isBusy}
                        onClick={() => void handleStartLogin(acc)}
                      >
                        Autenticar
                      </button>
                    )}
                    {!isPrimary && acc.enabled && (
                      <button
                        type="button"
                        className="button button--secondary"
                        disabled={disabled || isBusy}
                        onClick={() => void handleSetPrimary(acc)}
                      >
                        Tornar principal
                      </button>
                    )}
                    <button
                      type="button"
                      className="button button--secondary"
                      disabled={disabled || isBusy}
                      onClick={() => void handleToggleEnabled(acc)}
                    >
                      {acc.enabled ? 'Pausar' : 'Ativar'}
                    </button>
                    <button
                      type="button"
                      className="button button--secondary button--danger"
                      disabled={disabled || isBusy}
                      onClick={() => void handleDelete(acc)}
                    >
                      Remover
                    </button>
                  </div>
                </div>

                <div className="cli-accounts-panel__card-meta">
                  {acc.email && <span>E-mail: {acc.email}</span>}
                  {acc.account_kind === 'ssh_remote' && typeof acc.config.ssh_host === 'string' && (
                    <span>Host SSH: {acc.config.ssh_host}</span>
                  )}
                  {acc.has_proxy && acc.proxy_url_masked && <span>Proxy: {acc.proxy_url_masked}</span>}
                  {acc.last_health?.route_label && acc.last_health.latency_ms !== null && (
                    <span>
                      Rota ativa: {acc.last_health.route_label} ({acc.last_health.latency_ms} ms)
                    </span>
                  )}
                </div>

                {quota && (
                  <div className="cli-accounts-panel__quota-row">
                    {quota.five_hour_remaining_pct !== null && (
                      <span>5h: {Math.round(quota.five_hour_remaining_pct)}% livre</span>
                    )}
                    {quota.weekly_remaining_pct !== null && (
                      <span>Semanal: {Math.round(quota.weekly_remaining_pct)}% livre</span>
                    )}
                  </div>
                )}

                {acc.last_error && (
                  <p className="cli-accounts-panel__error">{acc.last_error}</p>
                )}

                {isActiveLogin && loginSession && (
                  <form
                    className="cli-accounts-panel__login-box"
                    {...loginGuard}
                    data-testid="cli-account-login-form"
                    onSubmit={(event) => void handleCompleteLogin(event)}
                  >
                    <strong>Autenticação OAuth sem navegador (perfil isolado)</strong>
                    <p className="cli-accounts-panel__lead">
                      1. Abra o link abaixo em uma janela anônima para não misturar com sua conta principal. 2. Após autorizar, cole o código ou a URL de retorno aqui.
                    </p>
                    <div className="cli-accounts-panel__login-url">{loginSession.auth_url}</div>
                    <div className="cli-accounts-panel__card-actions">
                      <button
                        type="button"
                        className="button button--secondary"
                        onClick={() => {
                          void navigator.clipboard?.writeText(loginSession.auth_url)
                          setNotice('Link de autenticação copiado.')
                        }}
                      >
                        Copiar link
                      </button>
                    </div>
                    <label className="cli-accounts-panel__field">
                      <span>Código ou URL de retorno</span>
                      <input
                        required
                        value={loginCode}
                        onChange={(event) => setLoginCode(event.target.value)}
                        placeholder="Cole o código (4/0...) ou a URL completa"
                        data-testid="cli-account-login-code-input"
                      />
                    </label>
                    <div className="cli-accounts-panel__card-actions">
                      <button
                        type="submit"
                        className="button button--primary"
                        data-testid="cli-account-login-complete-btn"
                        disabled={disabled || isBusy || !loginCode.trim()}
                      >
                        Confirmar login
                      </button>
                      <button
                        type="button"
                        className="button button--secondary"
                        onClick={() => {
                          setLoginAccountId(null)
                          setLoginSession(null)
                        }}
                      >
                        Cancelar
                      </button>
                    </div>
                  </form>
                )}
              </article>
            )
          })}
        </div>
      )}

      {overview.accounts.length >= 2 && (
        <div className="cli-accounts-panel__routing" data-testid="cli-accounts-routing-settings">
          <h4>Regras do modo automático</h4>
          <div className="cli-accounts-panel__grid">
            <label className="cli-accounts-panel__field">
              <span>Virar ao atingir cota semanal (%)</span>
              <input
                type="number"
                min={10}
                max={99}
                value={overview.routing.weekly_switch_pct}
                disabled={disabled || busyId === 'routing'}
                onChange={(event) => {
                  const val = Number(event.target.value)
                  if (Number.isFinite(val) && val >= 10 && val <= 99) {
                    void handleRoutingPatch({ weekly_switch_pct: val })
                  }
                }}
              />
            </label>
            <label className="cli-accounts-panel__field">
              <span>Virar ao atingir janela 5h (%)</span>
              <input
                type="number"
                min={10}
                max={99}
                value={overview.routing.five_hour_switch_pct}
                disabled={disabled || busyId === 'routing'}
                onChange={(event) => {
                  const val = Number(event.target.value)
                  if (Number.isFinite(val) && val >= 10 && val <= 99) {
                    void handleRoutingPatch({ five_hour_switch_pct: val })
                  }
                }}
              />
            </label>
          </div>
          <div className="cli-accounts-panel__toggles">
            <label className="provider-panel__toggle">
              <input
                type="checkbox"
                checked={overview.routing.sticky_by_conversation}
                disabled={disabled || busyId === 'routing'}
                onChange={(event) =>
                  void handleRoutingPatch({ sticky_by_conversation: event.target.checked })
                }
              />
              <span>Manter cada conversa fixada na mesma conta para preservar o cache de prompt</span>
            </label>
            <label className="provider-panel__toggle">
              <input
                type="checkbox"
                checked={overview.routing.fallback_to_local}
                disabled={disabled || busyId === 'routing'}
                onChange={(event) =>
                  void handleRoutingPatch({ fallback_to_local: event.target.checked })
                }
              />
              <span>Fallback automático para conta local se a rota SSH ficar indisponível</span>
            </label>
            <label className="provider-panel__toggle">
              <input
                type="checkbox"
                checked={overview.routing.stage_media_to_remote}
                disabled={disabled || busyId === 'routing'}
                onChange={(event) =>
                  void handleRoutingPatch({ stage_media_to_remote: event.target.checked })
                }
              />
              <span>Enviar anexos de mídia temporariamente para contas SSH remotas (removidos ao fim do turno)</span>
            </label>
          </div>
        </div>
      )}

      {notice && (
        <p className="cli-accounts-panel__notice" role="status">
          {notice}
        </p>
      )}
      {error && (
        <p className="cli-accounts-panel__error" role="alert">
          {error}
        </p>
      )}
    </section>
  )
}
