import { useEffect, useMemo, useSyncExternalStore } from 'react'
import type { ApiClient } from '../../api/client'
import {
  getCustomProviders,
  loadCustomProviders,
  providerNamesWith,
  subscribeCustomProviders,
  type CustomProvider,
} from '../../api/customProviders'
import type { ProviderName } from '../../api/providers'

/** The person's own OpenAI-compatible providers, enabled or not, kept in step with every change. */
export function useCustomProviders(client: ApiClient | undefined): readonly CustomProvider[] {
  const items = useSyncExternalStore(subscribeCustomProviders, getCustomProviders, getCustomProviders)
  useEffect(() => {
    // Without the list only the built-in providers show up, as before it existed.
    if (client) loadCustomProviders(client).catch(() => undefined)
  }, [client])
  return items
}

/** Built-in providers plus the person's enabled ones, for pickers. */
export function useProviderNames(client: ApiClient | undefined): ProviderName[] {
  const custom = useCustomProviders(client)
  return useMemo(() => providerNamesWith(custom), [custom])
}
