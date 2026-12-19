import { useCallback, useEffect, useRef, useState } from 'react'
import type { ApiClient } from '../../api/client'
import {
  getCliAccountsOverview,
  refreshCliAccountQuotas,
  testCliAccount,
  updateCliAccountRouting,
  type CliAccountsOverview,
  type CliAccountTestResponse,
  type CliConversationMode,
} from '../../api/cliAccounts'

const SUPPORTED_PROVIDERS = new Set(['google-antigravity'])
const SILENT_POLL_INTERVAL_MS = 60_000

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
  setPrimary: (accountId: string) => Promise<void>
  testAccount: (accountId: string) => Promise<CliAccountTestResponse | null>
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
  const silentAbortRef = useRef<AbortController | null>(null)

  const cancelSilentReload = useCallback(() => {
    silentAbortRef.current?.abort()
    silentAbortRef.current = null
  }, [])

  const reload = useCallback(async () => {
    cancelSilentReload()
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
  }, [cancelSilentReload, client, conversationId, model, normalizedProvider, supported])

  const silentReload = useCallback(async () => {
    if (!supported) return
    if (silentAbortRef.current && !silentAbortRef.current.signal.aborted) return
    const controller = new AbortController()
    silentAbortRef.current = controller
    try {
      const next = await getCliAccountsOverview(client, normalizedProvider, {
        conversationId: conversationId ?? null,
        model: model ?? null,
        signal: controller.signal,
      })
      if (!controller.signal.aborted) {
        setOverview(next)
      }
    } catch {
      // Silent background poll must never flash errors or wipe existing account state.
    } finally {
      if (silentAbortRef.current === controller) {
        silentAbortRef.current = null
      }
    }
  }, [client, conversationId, model, normalizedProvider, supported])

  useEffect(() => {
    cancelSilentReload()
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
      cancelSilentReload()
    }
  }, [cancelSilentReload, client, conversationId, model, normalizedProvider, supported, refreshSignal])

  const enabledCount = overview ? overview.accounts.filter((acc) => acc.enabled).length : 0
  const visible = supported && enabledCount >= 2

  useEffect(() => {
    if (!visible) return
    const timer = window.setInterval(() => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
      void silentReload()
    }, SILENT_POLL_INTERVAL_MS)
    const onFocus = () => {
      void silentReload()
    }
    window.addEventListener('focus', onFocus)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('focus', onFocus)
      cancelSilentReload()
    }
  }, [cancelSilentReload, silentReload, visible])

  const selectMode = useCallback(
    async (options: {
      scope: 'global' | 'conversation'
      mode: CliConversationMode
      accountId?: string | null
    }) => {
      if (!supported) return
      cancelSilentReload()
      setBusy(true)
      setError(null)
      try {
        const next = await updateCliAccountRouting(client, normalizedProvider, {
          scope: options.scope,
          conversation_id: conversationId ?? null,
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
    [cancelSilentReload, client, conversationId, normalizedProvider, supported],
  )

  const setPrimary = useCallback(
    async (accountId: string) => {
      if (!supported || !accountId) return
      cancelSilentReload()
      setBusy(true)
      setError(null)
      try {
        const next = await updateCliAccountRouting(client, normalizedProvider, {
          scope: 'global',
          conversation_id: conversationId ?? null,
          primary_account_id: accountId,
        })
        setOverview(next)
      } catch {
        setError('Não foi possível definir a conta principal agora.')
      } finally {
        setBusy(false)
      }
    },
    [cancelSilentReload, client, conversationId, normalizedProvider, supported],
  )

  const testAccount = useCallback(
    async (accountId: string): Promise<CliAccountTestResponse | null> => {
      if (!supported || !accountId) return null
      cancelSilentReload()
      setBusy(true)
      setError(null)
      try {
        const res = await testCliAccount(client, normalizedProvider, accountId)
        setOverview((prev) => {
          if (!prev) return prev
          return {
            ...prev,
            accounts: prev.accounts.map((acc) => (acc.id === res.account.id ? res.account : acc)),
          }
        })
        return res
      } catch {
        setError('Não foi possível testar a rota da conta agora.')
        return null
      } finally {
        setBusy(false)
      }
    },
    [cancelSilentReload, client, normalizedProvider, supported],
  )

  const refreshQuotas = useCallback(async () => {
    if (!supported) return
    cancelSilentReload()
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
  }, [cancelSilentReload, client, conversationId, normalizedProvider, supported])

  return {
    overview: supported ? overview : null,
    loading: supported ? loading : false,
    busy,
    error: supported ? error : null,
    visible,
    reload,
    selectMode,
    setPrimary,
    testAccount,
    refreshQuotas,
  }
}
