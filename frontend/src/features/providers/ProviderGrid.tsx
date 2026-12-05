import { useEffect, useRef } from 'react'
import { useLocation } from 'react-router-dom'
import { PROVIDER_NAMES, type ProviderName } from '../../api/providers'
import { useSession } from '../../app/useSession'
import { ProviderCard, type ProviderCardState } from './ProviderCard'

export type ProviderCardStates = Partial<Record<ProviderName, ProviderCardState>>

const SUBSCRIPTION_CLI_PROVIDERS = new Set<string>(['openai-codex', 'google-antigravity'])

export function ProviderGrid({ states }: { states: ProviderCardStates }) {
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

  return <section ref={gridRef} className="provider-grid" aria-label="Providers">
    {PROVIDER_NAMES.filter(
      (provider) =>
        (provider !== 'omniroute' || capabilities.omniroute) &&
        (!SUBSCRIPTION_CLI_PROVIDERS.has(provider) || provider in states || current === provider),
    ).map((provider, index) => <ProviderCard key={provider} provider={provider} state={states[provider] ?? { status: 'unconfigured', detail: '' }} index={index} current={current === provider} />)}
  </section>
}
