import { useCallback, useEffect, useRef, useState } from 'react'
import type { ApiClient } from '../../api/client'
import {
  getCliAccountsOverview,
  refreshCliAccountQuotas,
  updateCliAccountRouting,
  type CliAccountsOverview,
  type CliConversationMode,
} from '../../api/cliAccounts'

const SUPPORTED_PROVIDERS = new Set(['google-antigravity'])

export type UseCliAccountsOptions = {
  client: ApiClient
  provider: string | null | undefined
  conversationId?: string | null
  model?: string | null
  refreshSignal?: string | number
}

export type UseCliAccountsResult = {
  overview: CliAccountsOverview | null
  loading: boolean
  busy: boolean
  error: string | null
  visible: boolean
  reload: () => Promise<void>
  selectMode: (options: {
    scope: 'global' | 'conversation'
    mode: CliConversationMode
    accountId?: string | null
  }) => Promise<void>
  refreshQuotas: () => Promise<void>
}

export function useCliAccounts({
  client,
  provider,
  conversationId,
  model,
  refreshSignal,
}: UseCliAccountsOptions): UseCliAccountsResult {
  const normalizedProvider = (provider ?? '').trim().toLowerCase()
  const supported = SUPPORTED_PROVIDERS.has(normalizedProvider)
  const [overview, setOverview] = useState<CliAccountsOverview | null>(null)
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const abortRef = useRef<AbortController | null>(null)

  const reload = useCallback(async () => {
    if (!supported) {
      setOverview(null)
      setError(null)
      return
    }
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    setLoading(true)
    try {
      const next = await getCliAccountsOverview(client, normalizedProvider, {
        conversationId: conversationId ?? null,
        model: model ?? null,
        signal: controller.signal,
      })
      if (!controller.signal.aborted) {
        setOverview(next)
        setError(null)
      }
    } catch (err) {
      if (controller.signal.aborted || (err instanceof DOMException && err.name === 'AbortError')) {
        return
      }
      // Keep UI quiet on single-account or legacy test mocks where the route is unmocked.
      setOverview(null)
    } finally {
      if (!controller.signal.aborted) {
        setLoading(false)
      }
    }
  }, [client, conversationId, model, normalizedProvider, supported])

  useEffect(() => {
    if (!supported) {
      abortRef.current?.abort()
      return
    }
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    void getCliAccountsOverview(client, normalizedProvider, {
      conversationId: conversationId ?? null,
      model: model ?? null,
      signal: controller.signal,
    })
      .then((next) => {
        if (!controller.signal.aborted) {
          setOverview(next)
          setError(null)
        }
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || (err instanceof DOMException && err.name === 'AbortError')) {
          return
        }
        setOverview(null)
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setLoading(false)
        }
      })
    return () => {
      controller.abort()
    }
  }, [client, conversationId, model, normalizedProvider, supported, refreshSignal])

  const selectMode = useCallback(
    async (options: {
      scope: 'global' | 'conversation'
      mode: CliConversationMode
      accountId?: string | null
    }) => {
      if (!supported) return
      setBusy(true)
      setError(null)
      try {
        const next = await updateCliAccountRouting(client, normalizedProvider, {
          scope: options.scope,
          conversation_id: options.scope === 'conversation' ? (conversationId ?? null) : null,
          mode: options.mode,
          account_id: options.mode === 'fixed' ? (options.accountId ?? null) : null,
        })
        setOverview(next)
      } catch {
        setError('Não foi possível alterar a conta ativa agora.')
      } finally {
        setBusy(false)
      }
    },
    [client, conversationId, normalizedProvider, supported],
  )

  const refreshQuotas = useCallback(async () => {
    if (!supported) return
    setBusy(true)
    setError(null)
    try {
      const next = await refreshCliAccountQuotas(client, normalizedProvider, {
        conversationId: conversationId ?? null,
      })
      setOverview(next)
    } catch {
      setError('Não foi possível atualizar as cotas das contas agora.')
    } finally {
      setBusy(false)
    }
  }, [client, conversationId, normalizedProvider, supported])

  const enabledCount = overview ? overview.accounts.filter((acc) => acc.enabled).length : 0
  const visible = supported && enabledCount >= 2

  return {
    overview: supported ? overview : null,
    loading: supported ? loading : false,
    busy,
    error: supported ? error : null,
    visible,
    reload,
    selectMode,
    refreshQuotas,
  }
}
