import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
} from 'react'
import {
  accountKindLabel,
  accountStatusLabel,
  getPrimaryQuotaGroup,
  getQuotaGroup,
  type CliAccount,
  type CliAccountsOverview,
  type CliAccountTestResponse,
  type CliConversationMode,
} from '../../api/cliAccounts'
import { isKeyboardCaptureEvent } from '../keybindings/keyboardCapture'
import './CliAccountSwitcher.css'

export type CliAccountSwitcherProps = {
  overview: CliAccountsOverview | null
  conversationId?: string | null
  busy?: boolean
  error?: string | null
  disabled?: boolean
  onSelectMode: (options: {
    scope: 'global' | 'conversation'
    mode: CliConversationMode
    accountId?: string | null
  }) => Promise<void> | void
  onSetPrimary?: (accountId: string) => Promise<void> | void
  onTestAccount?: (accountId: string) => Promise<CliAccountTestResponse | null> | void
  onRefreshQuotas?: () => Promise<void> | void
  onOpenSettings?: () => void
}

type RouteTestEntry = {
  accountId: string
  label: string
  ok: boolean
  detail: string
}

function isRemoteAccount(account: CliAccount | undefined): boolean {
  return account?.account_kind === 'ssh_remote'
}

function dotTone(account: CliAccount | undefined, effectiveMode: string): string {
  if (!account) return 'cli-account-switcher__dot'
  if (
    account.status === 'unreachable' ||
    account.status === 'auth_required' ||
    account.status === 'exhausted' ||
    account.status === 'error'
  ) {
    return 'cli-account-switcher__dot cli-account-switcher__dot--danger'
  }
  if (account.status === 'cooldown') {
    return 'cli-account-switcher__dot cli-account-switcher__dot--warn'
  }
  if (effectiveMode === 'fixed_global' || effectiveMode === 'fixed_conversation') {
    return 'cli-account-switcher__dot cli-account-switcher__dot--fixed'
  }
  if (isRemoteAccount(account)) {
    return 'cli-account-switcher__dot cli-account-switcher__dot--remote'
  }
  return 'cli-account-switcher__dot cli-account-switcher__dot--local'
}

function fillClass(usedPct: number | null, isLocal: boolean): string {
  if (usedPct !== null) {
    if (usedPct >= 85) return 'cli-account-switcher__fill cli-account-switcher__fill--danger'
    if (usedPct >= 70) return 'cli-account-switcher__fill cli-account-switcher__fill--warn'
  }
  return isLocal
    ? 'cli-account-switcher__fill cli-account-switcher__fill--local'
    : 'cli-account-switcher__fill cli-account-switcher__fill--remote'
}

function modeBadgeText(effectiveMode: string, switchedByQuota: boolean): string {
  if (effectiveMode === 'fixed_conversation') return 'Aba'
  if (effectiveMode === 'fixed_global') return 'Fixa'
  if (switchedByQuota) return 'Reserva'
  return 'Auto'
}

function formatDecisionReasonPt(overview: CliAccountsOverview): string {
  const { decision, routing } = overview
  const raw = String(decision.reason || '')
  const weeklyPct = routing.weekly_switch_pct ?? 85
  const fiveHourPct = routing.five_hour_switch_pct ?? 80

  if (decision.effective_mode === 'fixed_conversation' || /fixed.*conversation/i.test(raw)) {
    return 'Fixada manualmente só nesta aba.'
  }
  if (decision.effective_mode === 'fixed_global' || /fixed.*global|^fixed\b/i.test(raw)) {
    return 'Fixada manualmente para o Orin todo.'
  }
  if (/sticky/i.test(raw)) {
    return `Mantida nesta aba para preservar o cache (~98%) — vira automaticamente em ${weeklyPct}% semanal ou ${fiveHourPct}% (5h).`
  }
  if (decision.switched_by_quota || /switched.*quota|quota threshold|due to quota/i.test(raw)) {
    return `Virada automática por cota (atingiu ${weeklyPct}% semanal ou ${fiveHourPct}% em 5h).`
  }
  if (/lowest usage|fallback/i.test(raw)) {
    return 'Usando a conta com menor uso disponível no momento (failover automático).'
  }
  if (/primary within quota|primary_auto/i.test(raw)) {
    return `Conta principal dentro do limite — vira sozinha em ${weeklyPct}% semanal ou ${fiveHourPct}% (5h).`
  }
  return `Automático ativo — vira ao atingir ${weeklyPct}% semanal ou ${fiveHourPct}% (5h).`
}

function formatRouteLabelPt(route: string | null): string {
  if (!route) return '—'
  const lower = route.toLowerCase()
  if (lower === 'local' || lower === 'local_fallback') return 'Local'
  if (lower === 'ssh:primary' || lower === 'primary' || lower === 'direct') return 'SSH direta'
  if (lower.startsWith('ssh:')) return `SSH (${route.slice(4)})`
  return route
}

function formatClockPt(iso: string | null): string {
  if (!iso) return ''
  try {
    const dt = new Date(iso)
    if (Number.isNaN(dt.getTime())) return ''
    return dt.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' })
  } catch {
    return ''
  }
}

export function CliAccountSwitcher({
  overview,
  conversationId,
  busy = false,
  error = null,
  disabled = false,
  onSelectMode,
  onSetPrimary,
  onTestAccount,
  onRefreshQuotas,
  onOpenSettings,
}: CliAccountSwitcherProps) {
  const [open, setOpen] = useState(false)
  const [scope, setScope] = useState<'global' | 'conversation'>('global')
  const [showRecent, setShowRecent] = useState(false)
  const [testingRoutes, setTestingRoutes] = useState(false)
  const [routeResults, setRouteResults] = useState<RouteTestEntry[]>([])
  const containerRef = useRef<HTMLDivElement | null>(null)

  const enabledAccounts = useMemo(
    () => (overview ? overview.accounts.filter((acc) => acc.enabled) : []),
    [overview],
  )

  const effectiveScope: 'global' | 'conversation' =
    conversationId && scope === 'conversation' ? 'conversation' : 'global'

  const decisionAccountId = overview?.decision.account_id ?? null
  const activeAccount = useMemo(
    () => enabledAccounts.find((acc) => acc.id === decisionAccountId) ?? enabledAccounts[0],
    [enabledAccounts, decisionAccountId],
  )

  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setOpen(false)
      }
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (isKeyboardCaptureEvent(event)) return
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        setOpen(false)
      }
    }
    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  useEffect(() => {
    if (enabledAccounts.length < 2) return
    const onShortcut = (event: KeyboardEvent) => {
      if (isKeyboardCaptureEvent(event)) return
      if (
        event.altKey &&
        event.shiftKey &&
        !event.ctrlKey &&
        !event.metaKey &&
        event.key.toLowerCase() === 'c'
      ) {
        event.preventDefault()
        setOpen((prev) => !prev)
      }
    }
    window.addEventListener('keydown', onShortcut)
    return () => window.removeEventListener('keydown', onShortcut)
  }, [enabledAccounts.length])

  if (!overview || enabledAccounts.length < 2) {
    return null
  }

  const activeQuota = activeAccount
    ? getPrimaryQuotaGroup(activeAccount, overview.decision.quota_group)
    : null
  const remainingPct =
    activeQuota && activeQuota.weekly_remaining_pct !== null
      ? Math.round(activeQuota.weekly_remaining_pct)
      : null

  const isAutoGlobal = overview.routing.mode === 'auto'
  const isAutoConv =
    overview.conversation_binding?.mode === 'auto' ||
    overview.conversation_binding?.mode === 'inherit' ||
    !overview.conversation_binding

  const isAutoSelected = effectiveScope === 'conversation' ? isAutoConv : isAutoGlobal
  const selectedFixedAccountId =
    effectiveScope === 'conversation'
      ? overview.conversation_binding?.mode === 'fixed'
        ? overview.conversation_binding.fixed_account_id
        : null
      : overview.routing.mode === 'fixed'
        ? overview.routing.fixed_account_id
        : null

  const recentBindings = (overview.recent_bindings ?? []).slice(0, 6)
  const reasonSummaryPt = formatDecisionReasonPt(overview)

  function handleContainerKeyDown(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (event.key === 'Escape' && open) {
      event.preventDefault()
      event.stopPropagation()
      setOpen(false)
    }
  }

  async function handleTestRoutes() {
    if (!onTestAccount || testingRoutes || busy) return
    const remotes = enabledAccounts.filter((acc) => acc.account_kind === 'ssh_remote')
    const targets = remotes.length > 0 ? remotes : enabledAccounts
    setTestingRoutes(true)
    const nextResults: RouteTestEntry[] = []
    try {
      for (const acc of targets) {
        const res = await onTestAccount(acc.id)
        if (!res) {
          nextResults.push({
            accountId: acc.id,
            label: acc.label,
            ok: false,
            detail: 'Falha ao testar conexão',
          })
          continue
        }
        const latency = res.account.last_health?.latency_ms
        const routeName = res.account.last_health?.route_label || formatRouteLabelPt(res.account.last_health?.route ?? null)
        if (res.result.ok) {
          const latencyText = typeof latency === 'number' ? `${latency} ms` : 'OK'
          nextResults.push({
            accountId: acc.id,
            label: acc.label,
            ok: true,
            detail: routeName && routeName !== '—' ? `${routeName} · ${latencyText}` : latencyText,
          })
        } else {
          nextResults.push({
            accountId: acc.id,
            label: acc.label,
            ok: false,
            detail: res.result.error || accountStatusLabel(res.result.status),
          })
        }
      }
      setRouteResults(nextResults)
    } finally {
      setTestingRoutes(false)
    }
  }

  return (
    <div
      className="cli-account-switcher"
      ref={containerRef}
      onKeyDown={handleContainerKeyDown}
      data-testid="cli-account-switcher"
    >
      <button
        type="button"
        className={`cli-account-switcher__trigger${open ? ' is-open' : ''}${
          isRemoteAccount(activeAccount) ? ' is-remote' : ' is-local'
        }`}
        disabled={disabled}
        aria-expanded={open}
        aria-haspopup="dialog"
        data-testid="cli-account-switcher-trigger"
        title="Conta ativa do Antigravity (Alt+Shift+C)"
        onClick={() => setOpen((prev) => !prev)}
      >
        <span
          className={dotTone(activeAccount, overview.decision.effective_mode)}
          aria-hidden="true"
        />
        <span className="cli-account-switcher__label">
          {activeAccount?.label ?? 'Antigravity'}
        </span>
        <span className="cli-account-switcher__mode">
          {modeBadgeText(overview.decision.effective_mode, overview.decision.switched_by_quota)}
        </span>
        {remainingPct !== null && (
          <span className="cli-account-switcher__pct">{remainingPct}%</span>
        )}
      </button>

      {open && (
        <div
          className="cli-account-switcher__panel"
          role="dialog"
          aria-label="Contas do Antigravity"
          data-testid="cli-account-switcher-panel"
        >
          <header className="cli-account-switcher__header">
            <div className="cli-account-switcher__title-group">
              <h3 className="cli-account-switcher__title">Contas Antigravity</h3>
              <span className="cli-account-switcher__context-pill">Contexto preservado</span>
            </div>
            <div className="cli-account-switcher__header-actions">
              {onRefreshQuotas && (
                <button
                  type="button"
                  className="cli-account-switcher__icon-btn"
                  disabled={busy || testingRoutes}
                  aria-label="Atualizar"
                  title="Atualizar cotas agora"
                  onClick={() => {
                    void onRefreshQuotas()
                  }}
                >
                  <span aria-hidden="true">↻</span>
                </button>
              )}
              <button
                type="button"
                className="cli-account-switcher__icon-btn"
                aria-label="Fechar"
                title="Fechar painel (Esc)"
                onClick={() => setOpen(false)}
              >
                <span aria-hidden="true">×</span>
              </button>
            </div>
          </header>

          <section
            className="cli-account-switcher__summary"
            data-testid="cli-account-switcher-summary"
          >
            <div className="cli-account-switcher__summary-head">
              <span
                className={dotTone(activeAccount, overview.decision.effective_mode)}
                aria-hidden="true"
              />
              <span className="cli-account-switcher__summary-title">
                {conversationId ? 'Próximo turno nesta aba: ' : 'Próximo turno: '}
                <strong>{activeAccount?.label ?? 'Antigravity'}</strong>
              </span>
            </div>
            <p className="cli-account-switcher__summary-reason">{reasonSummaryPt}</p>
          </section>

          <div className="cli-account-switcher__scope" role="tablist" aria-label="Escopo da troca">
            <button
              type="button"
              role="tab"
              aria-selected={effectiveScope === 'global'}
              className={`cli-account-switcher__scope-btn${effectiveScope === 'global' ? ' is-active' : ''}`}
              onClick={() => setScope('global')}
            >
              Orin todo
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={effectiveScope === 'conversation'}
              disabled={!conversationId}
              className={`cli-account-switcher__scope-btn${effectiveScope === 'conversation' ? ' is-active' : ''}`}
              onClick={() => setScope('conversation')}
            >
              Só esta aba
            </button>
          </div>

          <div className="cli-account-switcher__list">
            <button
              type="button"
              className={`cli-account-switcher__option${isAutoSelected ? ' is-selected' : ''}`}
              disabled={busy}
              data-testid="cli-account-option-auto"
              onClick={() => {
                void onSelectMode({
                  scope: effectiveScope,
                  mode: effectiveScope === 'conversation' ? 'inherit' : 'auto',
                  accountId: null,
                })
              }}
            >
              <div className="cli-account-switcher__option-head">
                <span className="cli-account-switcher__option-title">
                  <span className="cli-account-switcher__dot cli-account-switcher__dot--auto" aria-hidden="true" />
                  Automático
                </span>
                <span className="cli-account-switcher__badges">
                  <span className="cli-account-switcher__badge">
                    Vira em {overview.routing.weekly_switch_pct}% sem / {overview.routing.five_hour_switch_pct}% 5h
                  </span>
                </span>
              </div>
              <div className="cli-account-switcher__meta">
                <span>
                  {overview.routing.sticky_by_conversation
                    ? 'Mantém a conta por aba para preservar o cache e vira ao atingir o limite.'
                    : 'Escolhe automaticamente a conta principal disponível dentro da cota.'}
                </span>
              </div>
            </button>

            {enabledAccounts.map((acc) => {
              const geminiQuota = getPrimaryQuotaGroup(acc, 'gemini')
              const claudeGptQuota = getQuotaGroup(acc, 'claude_gpt')
              const isLocal = !isRemoteAccount(acc)
              const isSelected = selectedFixedAccountId === acc.id
              const isCurrentlyActive = activeAccount?.id === acc.id
              const isPrimary = overview.routing.primary_account_id === acc.id
              const hasGeminiBars =
                geminiQuota !== null &&
                (geminiQuota.weekly_used_pct !== null || geminiQuota.five_hour_used_pct !== null)

              return (
                <button
                  key={acc.id}
                  type="button"
                  className={`cli-account-switcher__option ${
                    isLocal ? 'cli-account-switcher__option--local' : 'cli-account-switcher__option--remote'
                  }${isSelected ? ' is-selected' : ''}`}
                  disabled={busy}
                  data-testid={`cli-account-option-${acc.id}`}
                  onClick={() => {
                    void onSelectMode({
                      scope: effectiveScope,
                      mode: 'fixed',
                      accountId: acc.id,
                    })
                  }}
                >
                  <div className="cli-account-switcher__option-head">
                    <span className="cli-account-switcher__option-title">
                      <span
                        className={dotTone(acc, isSelected ? 'fixed_global' : 'auto')}
                        aria-hidden="true"
                      />
                      <span className="cli-account-switcher__option-name">{acc.label}</span>
                    </span>
                    <span className="cli-account-switcher__badges">
                      <span
                        className={`cli-account-switcher__kind-badge ${
                          isLocal
                            ? 'cli-account-switcher__kind-badge--local'
                            : 'cli-account-switcher__kind-badge--remote'
                        }`}
                      >
                        {accountKindLabel(acc.account_kind)}
                      </span>
                      {isPrimary && <span className="cli-account-switcher__badge">Principal</span>}
                      {isCurrentlyActive && (
                        <span className="cli-account-switcher__badge cli-account-switcher__badge--active">
                          No turno
                        </span>
                      )}
                    </span>
                  </div>

                  <div className="cli-account-switcher__meta">
                    {acc.email && <span>{acc.email}</span>}
                    {acc.status !== 'active' && (
                      <span className="cli-account-switcher__status-alert">
                        {accountStatusLabel(acc.status)}
                      </span>
                    )}
                    {acc.last_health?.route_label && acc.last_health.latency_ms !== null && (
                      <span>
                        {acc.last_health.route_label} · {acc.last_health.latency_ms} ms
                      </span>
                    )}
                  </div>

                  {hasGeminiBars && geminiQuota && (
                    <div className="cli-account-switcher__bars">
                      <div className="cli-account-switcher__bar-item">
                        <div className="cli-account-switcher__bar-label">
                          <span>Gemini Semanal</span>
                          <span>
                            {geminiQuota.weekly_remaining_pct !== null
                              ? `${Math.round(geminiQuota.weekly_remaining_pct)}% livre`
                              : '—'}
                          </span>
                        </div>
                        <div className="cli-account-switcher__track">
                          <div
                            className={fillClass(geminiQuota.weekly_used_pct, isLocal)}
                            style={{
                              width: `${Math.min(100, Math.max(0, geminiQuota.weekly_used_pct ?? 0))}%`,
                            }}
                          />
                        </div>
                      </div>
                      <div className="cli-account-switcher__bar-item">
                        <div className="cli-account-switcher__bar-label">
                          <span>Gemini 5h</span>
                          <span>
                            {geminiQuota.five_hour_remaining_pct !== null
                              ? `${Math.round(geminiQuota.five_hour_remaining_pct)}% livre`
                              : '—'}
                          </span>
                        </div>
                        <div className="cli-account-switcher__track">
                          <div
                            className={fillClass(geminiQuota.five_hour_used_pct, isLocal)}
                            style={{
                              width: `${Math.min(100, Math.max(0, geminiQuota.five_hour_used_pct ?? 0))}%`,
                            }}
                          />
                        </div>
                      </div>
                    </div>
                  )}

                  {claudeGptQuota &&
                    (claudeGptQuota.weekly_remaining_pct !== null ||
                      claudeGptQuota.five_hour_remaining_pct !== null) && (
                      <div
                        className="cli-account-switcher__subquota"
                        data-testid={`cli-account-subquota-${acc.id}`}
                      >
                        <span>Claude/GPT:</span>
                        <strong>
                          {claudeGptQuota.weekly_remaining_pct !== null
                            ? `${Math.round(claudeGptQuota.weekly_remaining_pct)}% livre (semanal)`
                            : `${Math.round(claudeGptQuota.five_hour_remaining_pct ?? 0)}% livre (5h)`}
                        </strong>
                      </div>
                    )}
                </button>
              )
            })}
          </div>

          {onSetPrimary && (
            <div
              className="cli-account-switcher__primary-row"
              data-testid="cli-account-primary-selector"
            >
              <span className="cli-account-switcher__primary-label">Principal no Auto:</span>
              <div className="cli-account-switcher__mini-group">
                {enabledAccounts.map((acc) => {
                  const isPrimary = overview.routing.primary_account_id === acc.id
                  return (
                    <button
                      key={acc.id}
                      type="button"
                      disabled={busy}
                      data-testid={`cli-account-primary-${acc.id}`}
                      aria-pressed={isPrimary}
                      className={`cli-account-switcher__mini-btn${isPrimary ? ' is-active' : ''}`}
                      onClick={() => {
                        void onSetPrimary(acc.id)
                      }}
                    >
                      {acc.label}
                    </button>
                  )
                })}
              </div>
            </div>
          )}

          {routeResults.length > 0 && (
            <div
              className="cli-account-switcher__route-results"
              role="status"
              data-testid="cli-account-route-test-results"
            >
              {routeResults.map((entry) => (
                <div
                  key={entry.accountId}
                  className={`cli-account-switcher__route-row${entry.ok ? ' is-ok' : ' is-fail'}`}
                >
                  <span className="cli-account-switcher__route-name">{entry.label}</span>
                  <span className="cli-account-switcher__route-detail">{entry.detail}</span>
                </div>
              ))}
            </div>
          )}

          <div className="cli-account-switcher__recent">
            <button
              type="button"
              className="cli-account-switcher__recent-toggle"
              aria-expanded={showRecent}
              data-testid="cli-account-recent-bindings-toggle"
              onClick={() => setShowRecent((prev) => !prev)}
            >
              <span>Últimas abas e rotas ({recentBindings.length})</span>
              <span aria-hidden="true">{showRecent ? '▴' : '▾'}</span>
            </button>

            {showRecent && (
              <div
                className="cli-account-switcher__recent-list"
                data-testid="cli-account-recent-bindings-list"
              >
                {recentBindings.length === 0 ? (
                  <p className="cli-account-switcher__recent-empty">
                    Nenhuma aba registrada ainda.
                  </p>
                ) : (
                  recentBindings.map((item) => {
                    const isRemoteItem = item.account_kind === 'ssh_remote'
                    const clockText = formatClockPt(item.updated_at)
                    const labelText = item.account_label || item.account_id || 'Conta'
                    return (
                      <div key={item.conversation_id} className="cli-account-switcher__recent-item">
                        <div className="cli-account-switcher__recent-left">
                          <span
                            className={`cli-account-switcher__recent-badge ${
                              isRemoteItem
                                ? 'cli-account-switcher__recent-badge--remote'
                                : 'cli-account-switcher__recent-badge--local'
                            }`}
                          >
                            {labelText}
                          </span>
                          <span className="cli-account-switcher__recent-title">
                            {item.title || `Aba ${item.conversation_id.slice(0, 8)}`}
                          </span>
                        </div>
                        <span className="cli-account-switcher__recent-meta">
                          {formatRouteLabelPt(item.route)}
                          {clockText ? ` · ${clockText}` : ''}
                        </span>
                      </div>
                    )
                  })
                )}
              </div>
            )}
          </div>

          {error && (
            <p className="cli-account-switcher__error" role="alert">
              {error}
            </p>
          )}

          <footer className="cli-account-switcher__footer">
            <div className="cli-account-switcher__footer-actions">
              {onTestAccount && (
                <button
                  type="button"
                  className="button button--secondary quota-popover__refresh"
                  disabled={busy || testingRoutes}
                  data-testid="cli-account-test-routes-btn"
                  onClick={() => {
                    void handleTestRoutes()
                  }}
                >
                  {testingRoutes ? 'Testando…' : 'Testar rotas'}
                </button>
              )}
              {onOpenSettings && (
                <button
                  type="button"
                  className="button button--secondary quota-popover__refresh"
                  onClick={() => {
                    setOpen(false)
                    onOpenSettings()
                  }}
                >
                  Gerenciar
                </button>
              )}
            </div>
          </footer>
        </div>
      )}
    </div>
  )
}
