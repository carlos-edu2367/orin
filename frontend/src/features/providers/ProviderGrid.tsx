import { useEffect, useRef } from 'react'
import { Link, useLocation } from 'react-router-dom'
import type { CustomProvider } from '../../api/customProviders'
import { PROVIDER_NAMES, type ProviderName } from '../../api/providers'
import { useSession } from '../../app/useSession'
import { NEW_CUSTOM_PROVIDER } from './newCustomProviderPath'
import { ProviderCard, type ProviderCardState } from './ProviderCard'

export type ProviderCardStates = Partial<Record<ProviderName, ProviderCardState>>

const SUBSCRIPTION_CLI_PROVIDERS = new Set<string>(['openai-codex', 'google-antigravity'])

const NO_CUSTOM_PROVIDERS: readonly CustomProvider[] = []

export function ProviderGrid({ states, custom = NO_CUSTOM_PROVIDERS }: { states: ProviderCardStates; custom?: readonly CustomProvider[] }) {
  const location = useLocation()
  const pathname = location.pathname
  const { capabilities } = useSession()
  const gridRef = useRef<HTMLElement>(null)
  const current = pathname.startsWith('/settings/providers/') ? pathname.split('/').at(-1) : null
  const focusProvider = (location.state as { focusProvider?: string } | null)?.focusProvider

  useEffect(() => {
    if (!focusProvider) return
    const target = gridRef.current?.querySelector<HTMLAnchorElement>(
      `a[href="/settings/providers/${focusProvider}"]`,
    )
    target?.focus()
  }, [focusProvider])

  const builtin = PROVIDER_NAMES.filter(
      (provider) =>
        (provider !== 'omniroute' || capabilities.omniroute) &&
        (!SUBSCRIPTION_CLI_PROVIDERS.has(provider) || provider in states || current === provider),
    )
  const providers: ProviderName[] = [...builtin, ...custom.map((item) => item.provider)]

  return <section ref={gridRef} className="provider-grid" aria-label="Providers">
    {providers.map((provider, index) => <ProviderCard key={provider} provider={provider} state={states[provider] ?? { status: 'unconfigured', detail: '' }} index={index} current={current === provider} />)}
    <Link
      to={`/settings/providers/${NEW_CUSTOM_PROVIDER}`}
      className="provider-card provider-card--new"
      aria-current={current === NEW_CUSTOM_PROVIDER ? 'true' : undefined}
      data-testid="provider-card-new-custom"
    >
      <span className="provider-card__mark" aria-hidden="true">+</span>
      <strong className="provider-card__name">Provedor personalizado</strong>
      <span className="provider-card__status">API compatível, http ou https</span>
    </Link>
  </section>
}
