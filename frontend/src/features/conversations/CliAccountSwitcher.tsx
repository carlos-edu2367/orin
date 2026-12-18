import { useEffect, useMemo, useRef, useState } from 'react'
import {
  accountKindLabel,
  accountStatusLabel,
  getPrimaryQuotaGroup,
  type CliAccount,
  type CliAccountsOverview,
  type CliConversationMode,
} from '../../api/cliAccounts'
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
  onRefreshQuotas?: () => Promise<void> | void
  onOpenSettings?: () => void
}

function dotTone(account: CliAccount | undefined, effectiveMode: string): string {
  if (!account) return 'cli-account-switcher__dot'
  if (account.status === 'unreachable' || account.status === 'auth_required' || account.status === 'exhausted') {
    return 'cli-account-switcher__dot cli-account-switcher__dot--danger'
  }
  if (account.status === 'cooldown') {
    return 'cli-account-switcher__dot cli-account-switcher__dot--warn'
  }
  if (effectiveMode === 'fixed_global' || effectiveMode === 'fixed_conversation') {
    return 'cli-account-switcher__dot cli-account-switcher__dot--fixed'
  }
  return 'cli-account-switcher__dot'
}

function fillClass(usedPct: number | null): string {
  if (usedPct === null) return 'cli-account-switcher__fill'
  if (usedPct >= 90) return 'cli-account-switcher__fill cli-account-switcher__fill--danger'
  if (usedPct >= 75) return 'cli-account-switcher__fill cli-account-switcher__fill--warn'
  return 'cli-account-switcher__fill'
}

function modeBadgeText(effectiveMode: string): string {
  if (effectiveMode === 'fixed_conversation') return 'Aba'
  if (effectiveMode === 'fixed_global') return 'Fixa'
  return 'Auto'
}

export function CliAccountSwitcher({
  overview,
  conversationId,
  busy = false,
  error = null,
  disabled = false,
  onSelectMode,
  onRefreshQuotas,
  onOpenSettings,
}: CliAccountSwitcherProps) {
  const [open, setOpen] = useState(false)
  const [scope, setScope] = useState<'global' | 'conversation'>('global')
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
      if (event.key === 'Escape') {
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
      if (event.altKey && event.shiftKey && event.key.toLowerCase() === 'c') {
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

  const isGlobalAuto = overview.routing.mode === 'auto'
  const isConvAuto =
    overview.conversation_binding?.mode === 'auto' ||
    overview.conversation_binding?.mode === 'inherit' ||
    !overview.conversation_binding
  const isAutoSelected = effectiveScope === 'conversation' ? isConvAuto : isGlobalAuto

  const selectedFixedId =
    effectiveScope === 'conversation'
      ? overview.conversation_binding?.mode === 'fixed'
        ? overview.conversation_binding.fixed_account_id
        : null
      : overview.routing.mode === 'fixed'
        ? overview.routing.fixed_account_id
        : null

  return (
    <div className="cli-account-switcher" ref={containerRef} data-testid="cli-account-switcher">
      <button
        type="button"
        className={`cli-account-switcher__trigger${open ? ' is-open' : ''}`}
        data-testid="cli-account-switcher-trigger"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={`Conta Antigravity ativa: ${activeAccount?.label ?? 'Padrão'}`}
        title="Alternar conta do Antigravity (Alt+Shift+C)"
        disabled={disabled}
        onClick={() => setOpen((prev) => !prev)}
      >
        <span className={dotTone(activeAccount, overview.decision.effective_mode)} aria-hidden="true" />
        <span className="cli-account-switcher__label">{activeAccount?.label ?? 'Antigravity'}</span>
        <span className="cli-account-switcher__mode">{modeBadgeText(overview.decision.effective_mode)}</span>
        {remainingPct !== null && <span className="cli-account-switcher__pct">{remainingPct}%</span>}
      </button>

      {open && (
        <div
          className="cli-account-switcher__panel"
          role="dialog"
          aria-label="Contas do Google Antigravity"
          data-testid="cli-account-switcher-panel"
        >
          <header className="cli-account-switcher__header">
            <div>
              <h4 className="cli-account-switcher__title">Contas Antigravity</h4>
              <p className="cli-account-switcher__subtitle">
                Trocar de conta mantém todo o contexto desta conversa.
              </p>
            </div>
            <div className="cli-account-switcher__header-actions">
              {onRefreshQuotas && (
                <button
                  type="button"
                  className="button button--secondary quota-popover__refresh"
                  disabled={busy}
                  onClick={() => void onRefreshQuotas()}
                >
                  {busy ? 'Atualizando…' : 'Atualizar'}
                </button>
              )}
              <button
                type="button"
                className="quota-popover__close"
                aria-label="Fechar seletor de contas"
                onClick={() => setOpen(false)}
              >
                ×
              </button>
            </div>
          </header>

          <div className="cli-account-switcher__scope" role="tablist" aria-label="Escopo da seleção">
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
              data-testid="cli-account-option-auto"
              disabled={busy}
              className={`cli-account-switcher__option${isAutoSelected ? ' is-selected' : ''}`}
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
                  <span className="cli-account-switcher__dot" aria-hidden="true" />
                  Automático (cache + failover)
                </span>
                {isAutoSelected && (
                  <span className="cli-account-switcher__badge cli-account-switcher__badge--active">
                    Ativo
                  </span>
                )}
              </div>
              <div className="cli-account-switcher__meta">
                <span>
                  Vira ao atingir {overview.routing.weekly_switch_pct}% semanal ou{' '}
                  {overview.routing.five_hour_switch_pct}% (5h)
                </span>
                {overview.routing.sticky_by_conversation && <span>Fixada por aba</span>}
              </div>
            </button>

            {enabledAccounts.map((acc) => {
              const quota = getPrimaryQuotaGroup(acc, overview.decision.quota_group)
              const isSelected = selectedFixedId === acc.id
              const isCurrentlyActive = overview.decision.account_id === acc.id
              const isPrimary = overview.routing.primary_account_id === acc.id

              return (
                <button
                  key={acc.id}
                  type="button"
                  data-testid={`cli-account-option-${acc.id}`}
                  disabled={busy}
                  className={`cli-account-switcher__option${isSelected ? ' is-selected' : ''}`}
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
                      {acc.label}
                    </span>
                    <span className="cli-account-switcher__badges">
                      {isPrimary && <span className="cli-account-switcher__badge">Principal</span>}
                      {isCurrentlyActive && (
                        <span className="cli-account-switcher__badge cli-account-switcher__badge--active">
                          Em uso
                        </span>
                      )}
                    </span>
                  </div>

                  <div className="cli-account-switcher__meta">
                    <span>{accountKindLabel(acc.account_kind)}</span>
                    {acc.email && <span>{acc.email}</span>}
                    {acc.status !== 'active' && <span>{accountStatusLabel(acc.status)}</span>}
                    {acc.last_health?.route_label && acc.last_health.latency_ms !== null && (
                      <span>
                        {acc.last_health.route_label} · {acc.last_health.latency_ms} ms
                      </span>
                    )}
                  </div>

                  {quota && (quota.weekly_used_pct !== null || quota.five_hour_used_pct !== null) && (
                    <div className="cli-account-switcher__bars">
                      <div className="cli-account-switcher__bar-item">
                        <div className="cli-account-switcher__bar-label">
                          <span>5h</span>
                          <span>
                            {quota.five_hour_remaining_pct !== null
                              ? `${Math.round(quota.five_hour_remaining_pct)}% livre`
                              : '—'}
                          </span>
                        </div>
                        <div className="cli-account-switcher__track">
                          <div
                            className={fillClass(quota.five_hour_used_pct)}
                            style={{ width: `${Math.min(100, Math.max(0, quota.five_hour_used_pct ?? 0))}%` }}
                          />
                        </div>
                      </div>
                      <div className="cli-account-switcher__bar-item">
                        <div className="cli-account-switcher__bar-label">
                          <span>Semanal</span>
                          <span>
                            {quota.weekly_remaining_pct !== null
                              ? `${Math.round(quota.weekly_remaining_pct)}% livre`
                              : '—'}
                          </span>
                        </div>
                        <div className="cli-account-switcher__track">
                          <div
                            className={fillClass(quota.weekly_used_pct)}
                            style={{ width: `${Math.min(100, Math.max(0, quota.weekly_used_pct ?? 0))}%` }}
                          />
                        </div>
                      </div>
                    </div>
                  )}
                </button>
              )
            })}
          </div>

          {error && (
            <p className="cli-account-switcher__error" role="alert">
              {error}
            </p>
          )}

          <footer className="cli-account-switcher__footer">
            <span>{overview.decision.reason || 'Roteamento ativo'}</span>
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
          </footer>
        </div>
      )}
    </div>
  )
}
