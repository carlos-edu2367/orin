import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import {
  CLI_SETUP_PROVIDERS,
  cancelCliSetupLogin,
  completeCliSetupLogin,
  configureProvider,
  getAllCliSetupStatus,
  getCliSetupStatus,
  installCliProvider,
  pollCliSetupLogin,
  startCliSetupLogin,
  testCliProvider,
  type CliSetupInstallResult,
  type CliSetupProviderId,
  type CliSetupStatus,
  type ProviderName,
} from '../../api/providers'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import { useI18n, type TranslationKey } from '../../i18n'
import {
  getDefaultRecommendedModelId,
  humanizeCliDiagnosis,
  humanizeProviderError,
} from './recommendedModels'
import './cliSetup.css'

export type SubscriptionCliCardsProps = {
  client?: ApiClient
  compact?: boolean
  onConnected?: (provider: CliSetupProviderId, status: CliSetupStatus) => void
  onSelectDefault?: (orinProvider: ProviderName, modelId?: string) => void
  activeDefaultProvider?: string
  initialStatuses?: CliSetupStatus[]
  singleProvider?: CliSetupProviderId
  showAntigravityActivation?: boolean
  onStatusesLoaded?: (statuses: CliSetupStatus[]) => void
}

type ProviderFlowPhase =
  | 'idle'
  | 'installing'
  | 'starting_login'
  | 'waiting_browser'
  | 'waiting_code'
  | 'completing_code'
  | 'manual_download'

type ProviderCardRuntime = {
  phase: ProviderFlowPhase
  sessionId: string | null
  authUrl: string | null
  codeInput: string
  error: string | null
  installResult: CliSetupInstallResult | null
  testing: boolean
  testFeedback: { ok: boolean; message: string } | null
  activating: boolean
  activated: boolean
  riskAck: boolean
}

const DEFAULT_RUNTIME: ProviderCardRuntime = {
  phase: 'idle',
  sessionId: null,
  authUrl: null,
  codeInput: '',
  error: null,
  installResult: null,
  testing: false,
  testFeedback: null,
  activating: false,
  activated: false,
  riskAck: false,
}

const PROVIDER_COPY: Record<
  CliSetupProviderId,
  { nameKey: TranslationKey; descKey: TranslationKey; orinProvider: ProviderName }
> = {
  'claude-cli': {
    nameKey: 'settings.aiModels.cliSetup.providers.claude.name',
    descKey: 'settings.aiModels.cliSetup.providers.claude.description',
    orinProvider: 'anthropic',
  },
  'openai-codex': {
    nameKey: 'settings.aiModels.cliSetup.providers.codex.name',
    descKey: 'settings.aiModels.cliSetup.providers.codex.description',
    orinProvider: 'openai-codex',
  },
  'google-antigravity': {
    nameKey: 'settings.aiModels.cliSetup.providers.antigravity.name',
    descKey: 'settings.aiModels.cliSetup.providers.antigravity.description',
    orinProvider: 'google-antigravity',
  },
}

const POLL_INTERVAL_MS = 2000

function safeOpenExternal(url: string): void {
  try {
    if (typeof window !== 'undefined' && typeof window.open === 'function') {
      window.open(url, '_blank', 'noopener,noreferrer')
    }
  } catch {
    // Ignore popup errors; inline fallback link is always provided
  }
}

function buildDefaultStatus(provider: CliSetupProviderId): CliSetupStatus {
  const isAgy = provider === 'google-antigravity'
  return {
    provider,
    orin_provider: PROVIDER_COPY[provider].orinProvider,
    installed: false,
    version: null,
    supported: false,
    authenticated: false,
    email: null,
    can_auto_install: !isAgy,
    install_method: isAgy ? 'manual_download' : 'npm',
    requires_code_paste: isAgy,
    requires_risk_ack: isAgy,
    login_command:
      provider === 'claude-cli'
        ? 'claude auth login'
        : provider === 'openai-codex'
          ? 'codex login'
          : 'agy auth login --no-browser',
    manual_install_command:
      provider === 'claude-cli'
        ? 'npm install -g @anthropic-ai/claude-code'
        : provider === 'openai-codex'
          ? 'npm install -g @openai/codex'
          : 'https://antigravity.google',
    download_url:
      provider === 'claude-cli'
        ? 'https://docs.anthropic.com/en/docs/claude-code'
        : provider === 'openai-codex'
          ? 'https://github.com/openai/codex'
          : 'https://antigravity.google',
    npm_available: true,
  }
}

export function SubscriptionCliCards({
  client: providedClient,
  compact = false,
  onConnected,
  onSelectDefault,
  activeDefaultProvider,
  initialStatuses,
  singleProvider,
  showAntigravityActivation = true,
  onStatusesLoaded,
}: SubscriptionCliCardsProps) {
  const client = useMemo(() => providedClient ?? createBrowserApiClient(), [providedClient])
  const { t } = useI18n()
  const protectedSurface = useProtectedSurface()

  const visibleProviders = useMemo<readonly CliSetupProviderId[]>(
    () => (singleProvider ? [singleProvider] : CLI_SETUP_PROVIDERS),
    [singleProvider],
  )

  const [statuses, setStatuses] = useState<Record<CliSetupProviderId, CliSetupStatus>>(() => {
    const map: Record<CliSetupProviderId, CliSetupStatus> = {
      'claude-cli': buildDefaultStatus('claude-cli'),
      'openai-codex': buildDefaultStatus('openai-codex'),
      'google-antigravity': buildDefaultStatus('google-antigravity'),
    }
    if (initialStatuses) {
      for (const item of initialStatuses) {
        map[item.provider] = item
      }
    }
    return map
  })

  const [loading, setLoading] = useState<boolean>(!initialStatuses)
  const [refreshing, setRefreshing] = useState<boolean>(false)
  const [runtimeByProvider, setRuntimeByProvider] = useState<
    Record<CliSetupProviderId, ProviderCardRuntime>
  >({
    'claude-cli': { ...DEFAULT_RUNTIME },
    'openai-codex': { ...DEFAULT_RUNTIME },
    'google-antigravity': { ...DEFAULT_RUNTIME },
  })

  const pollTimersRef = useRef<Partial<Record<CliSetupProviderId, ReturnType<typeof setTimeout>>>>({})
  const mountedRef = useRef(true)

  const clearPollTimer = useCallback((provider: CliSetupProviderId) => {
    const timer = pollTimersRef.current[provider]
    if (timer !== undefined) {
      clearTimeout(timer)
      delete pollTimersRef.current[provider]
    }
  }, [])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      for (const provider of CLI_SETUP_PROVIDERS) {
        clearPollTimer(provider)
      }
    }
  }, [clearPollTimer])

  const updateRuntime = useCallback(
    (
      provider: CliSetupProviderId,
      updater:
        | Partial<ProviderCardRuntime>
        | ((prev: ProviderCardRuntime) => ProviderCardRuntime),
    ) => {
      setRuntimeByProvider((prev) => {
        const current = prev[provider] ?? DEFAULT_RUNTIME
        const next = typeof updater === 'function' ? updater(current) : { ...current, ...updater }
        return { ...prev, [provider]: next }
      })
    },
    [],
  )

  const updateSingleStatus = useCallback((nextStatus: CliSetupStatus) => {
    setStatuses((prev) => ({
      ...prev,
      [nextStatus.provider]: nextStatus,
    }))
  }, [])

  const loadStatuses = useCallback(
    async (refresh = false, signal?: AbortSignal) => {
      if (refresh) setRefreshing(true)
      else setLoading(true)
      try {
        if (singleProvider) {
          const single = await getCliSetupStatus(client, singleProvider, { refresh, signal })
          if (!mountedRef.current || signal?.aborted) return
          setStatuses((prev) => ({ ...prev, [single.provider]: single }))
          onStatusesLoaded?.([single])
        } else {
          const all = await getAllCliSetupStatus(client, { refresh, signal })
          if (!mountedRef.current || signal?.aborted) return
          setStatuses((prev) => {
            const next = { ...prev }
            for (const item of all) {
              next[item.provider] = item
            }
            return next
          })
          onStatusesLoaded?.(all)
        }
      } catch (error) {
        if (signal?.aborted || (error instanceof DOMException && error.name === 'AbortError')) {
          return
        }
      } finally {
        if (mountedRef.current && !signal?.aborted) {
          setLoading(false)
          setRefreshing(false)
        }
      }
    },
    [client, onStatusesLoaded, singleProvider],
  )

  useEffect(() => {
    if (initialStatuses) return
    const controller = new AbortController()
    const promise = singleProvider
      ? getCliSetupStatus(client, singleProvider, { refresh: false, signal: controller.signal }).then(
          (single) => [single],
        )
      : getAllCliSetupStatus(client, { refresh: false, signal: controller.signal })

    promise
      .then((items) => {
        if (!mountedRef.current || controller.signal.aborted) return
        setStatuses((prev) => {
          const next = { ...prev }
          for (const item of items) {
            next[item.provider] = item
          }
          return next
        })
        onStatusesLoaded?.(items)
      })
      .catch(() => undefined)
      .finally(() => {
        if (mountedRef.current && !controller.signal.aborted) {
          setLoading(false)
        }
      })

    return () => {
      controller.abort()
    }
  }, [client, initialStatuses, onStatusesLoaded, singleProvider])

  const handleBecameConnected = useCallback(
    async (provider: CliSetupProviderId, nextStatus: CliSetupStatus) => {
      clearPollTimer(provider)
      updateSingleStatus(nextStatus)
      updateRuntime(provider, {
        phase: 'idle',
        sessionId: null,
        authUrl: null,
        codeInput: '',
        error: null,
        installResult: null,
      })

      if (provider === 'openai-codex') {
        try {
          await configureProvider(client, 'openai-codex', { apiKey: '', enabled: true })
          if (mountedRef.current) {
            updateRuntime(provider, { activated: true })
          }
        } catch {
          // Best-effort activation; user can also activate manually
        }
      }

      onConnected?.(provider, nextStatus)
    },
    [clearPollTimer, client, onConnected, updateRuntime, updateSingleStatus],
  )

  const schedulePoll = useCallback(
    (provider: CliSetupProviderId, sessionId: string) => {
      clearPollTimer(provider)
      const runTick = () => {
        pollTimersRef.current[provider] = setTimeout(() => {
          void (async () => {
            try {
              const result = await pollCliSetupLogin(client, provider, sessionId)
              if (!mountedRef.current) return
              updateSingleStatus(result.status)

              if (result.state === 'completed' || result.authenticated) {
                await handleBecameConnected(provider, result.status)
                return
              }

              if (result.state === 'expired') {
                updateRuntime(provider, {
                  phase: 'idle',
                  sessionId: null,
                  error: t('settings.aiModels.cliSetup.feedback.loginExpired'),
                })
                return
              }

              if (result.state === 'cancelled') {
                updateRuntime(provider, {
                  phase: 'idle',
                  sessionId: null,
                  error: null,
                })
                return
              }

              if (result.state === 'failed') {
                updateRuntime(provider, {
                  phase: 'idle',
                  sessionId: null,
                  error: t('settings.aiModels.cliSetup.feedback.loginFailed'),
                })
                return
              }

              updateRuntime(provider, (prev) => ({
                ...prev,
                phase: result.requires_code ? 'waiting_code' : 'waiting_browser',
                authUrl: result.auth_url ?? prev.authUrl,
              }))

              if (!result.requires_code) {
                runTick()
              }
            } catch {
              if (!mountedRef.current) return
              updateRuntime(provider, {
                phase: 'idle',
                sessionId: null,
                error: t('settings.aiModels.cliSetup.feedback.loginFailed'),
              })
            }
          })()
        }, POLL_INTERVAL_MS)
      }
      runTick()
    },
    [clearPollTimer, client, handleBecameConnected, t, updateRuntime, updateSingleStatus],
  )

  const startLoginFlow = useCallback(
    async (provider: CliSetupProviderId) => {
      clearPollTimer(provider)
      updateRuntime(provider, {
        phase: 'starting_login',
        error: null,
        testFeedback: null,
      })
      try {
        const result = await startCliSetupLogin(client, provider)
        if (!mountedRef.current) return
        updateSingleStatus(result.status)

        if (result.auth_url) {
          safeOpenExternal(result.auth_url)
        }

        if (result.state === 'completed' || result.authenticated || result.status.authenticated) {
          await handleBecameConnected(provider, result.status)
          return
        }

        if (result.state === 'failed') {
          updateRuntime(provider, {
            phase: 'idle',
            sessionId: null,
            authUrl: null,
            error: t('settings.aiModels.cliSetup.feedback.loginFailed'),
          })
          return
        }

        const needsCode = result.requires_code || result.state === 'waiting_code'
        updateRuntime(provider, {
          phase: needsCode ? 'waiting_code' : 'waiting_browser',
          sessionId: result.session_id,
          authUrl: result.auth_url,
          codeInput: '',
          error: null,
        })

        if (!needsCode && result.session_id) {
          schedulePoll(provider, result.session_id)
        }
      } catch (error) {
        if (!mountedRef.current) return
        updateRuntime(provider, {
          phase: 'idle',
          sessionId: null,
          error: humanizeProviderError(error, t),
        })
      }
    },
    [clearPollTimer, client, handleBecameConnected, schedulePoll, t, updateRuntime, updateSingleStatus],
  )

  const handlePrimaryAction = useCallback(
    async (provider: CliSetupProviderId) => {
      const status = statuses[provider]
      if (!status.installed || !status.supported) {
        if (!status.can_auto_install) {
          safeOpenExternal(status.download_url || 'https://antigravity.google')
          updateRuntime(provider, {
            phase: 'manual_download',
            error: null,
            installResult: null,
          })
          return
        }

        updateRuntime(provider, {
          phase: 'installing',
          error: null,
          installResult: null,
          testFeedback: null,
        })

        try {
          const result = await installCliProvider(client, provider)
          if (!mountedRef.current) return
          updateSingleStatus(result.status)

          if (result.ok && (result.detected_after || result.already_installed || result.status.installed)) {
            if (result.status.authenticated && result.status.supported) {
              await handleBecameConnected(provider, result.status)
            } else {
              await startLoginFlow(provider)
            }
            return
          }

          const friendlyError =
            result.error_code === 'npm_not_found'
              ? t('settings.aiModels.cliSetup.feedback.npmNotFound')
              : t('settings.aiModels.cliSetup.feedback.installFailed')
          updateRuntime(provider, {
            phase: 'idle',
            installResult: result,
            error: friendlyError,
          })
        } catch (error) {
          if (!mountedRef.current) return
          updateRuntime(provider, {
            phase: 'idle',
            error: humanizeProviderError(error, t),
          })
        }
        return
      }

      if (!status.authenticated) {
        await startLoginFlow(provider)
      }
    },
    [client, handleBecameConnected, startLoginFlow, statuses, t, updateRuntime, updateSingleStatus],
  )

  const handleCompleteCode = useCallback(
    async (provider: CliSetupProviderId) => {
      const rt = runtimeByProvider[provider]
      const cleaned = rt.codeInput.trim()
      if (!cleaned) {
        updateRuntime(provider, { error: t('settings.aiModels.cliSetup.feedback.codeRequired') })
        return
      }
      if (!rt.sessionId) return

      updateRuntime(provider, { phase: 'completing_code', error: null })
      try {
        const result = await completeCliSetupLogin(client, provider, rt.sessionId, cleaned)
        if (!mountedRef.current) return
        updateSingleStatus(result.status)

        if (result.state === 'completed' || result.authenticated || result.status.authenticated) {
          await handleBecameConnected(provider, result.status)
          return
        }

        updateRuntime(provider, {
          phase: 'waiting_code',
          error: t('settings.aiModels.cliSetup.feedback.loginFailed'),
        })
      } catch (error) {
        if (!mountedRef.current) return
        updateRuntime(provider, {
          phase: 'waiting_code',
          error: humanizeProviderError(error, t),
        })
      }
    },
    [client, handleBecameConnected, runtimeByProvider, t, updateRuntime, updateSingleStatus],
  )

  const handleCancelLogin = useCallback(
    async (provider: CliSetupProviderId) => {
      clearPollTimer(provider)
      const sessionId = runtimeByProvider[provider].sessionId
      updateRuntime(provider, {
        phase: 'idle',
        sessionId: null,
        authUrl: null,
        codeInput: '',
        error: null,
      })
      if (sessionId) {
        try {
          await cancelCliSetupLogin(client, provider, sessionId)
        } catch {
          // Ignore cancel errors
        }
      }
    },
    [clearPollTimer, client, runtimeByProvider, updateRuntime],
  )

  const handleRecheckAfterManualDownload = useCallback(
    async (provider: CliSetupProviderId) => {
      setRefreshing(true)
      try {
        const next = await getCliSetupStatus(client, provider, { refresh: true })
        if (!mountedRef.current) return
        updateSingleStatus(next)
        if (next.installed && next.supported) {
          if (next.authenticated) {
            await handleBecameConnected(provider, next)
          } else {
            updateRuntime(provider, { phase: 'idle', error: null })
          }
        }
      } catch (error) {
        if (!mountedRef.current) return
        updateRuntime(provider, { error: humanizeProviderError(error, t) })
      } finally {
        if (mountedRef.current) setRefreshing(false)
      }
    },
    [client, handleBecameConnected, t, updateRuntime, updateSingleStatus],
  )

  const handleTestConnection = useCallback(
    async (provider: CliSetupProviderId) => {
      updateRuntime(provider, { testing: true, testFeedback: null, error: null })
      try {
        const result = await testCliProvider(client, provider)
        if (!mountedRef.current) return
        updateSingleStatus(result.status)
        updateRuntime(provider, {
          testing: false,
          testFeedback: {
            ok: result.ok && result.connected,
            message: humanizeCliDiagnosis(result.diagnosis_code, t),
          },
        })
      } catch (error) {
        if (!mountedRef.current) return
        updateRuntime(provider, {
          testing: false,
          testFeedback: {
            ok: false,
            message: humanizeProviderError(error, t),
          },
        })
      }
    },
    [client, t, updateRuntime, updateSingleStatus],
  )

  const handleActivateAntigravity = useCallback(async () => {
    const provider: CliSetupProviderId = 'google-antigravity'
    const rt = runtimeByProvider[provider]
    if (!rt.riskAck) return
    updateRuntime(provider, { activating: true, error: null })
    try {
      await configureProvider(client, 'google-antigravity', {
        apiKey: '',
        enabled: true,
        riskAcknowledged: true,
      })
      if (!mountedRef.current) return
      updateRuntime(provider, {
        activating: false,
        activated: true,
        testFeedback: {
          ok: true,
          message: t('settings.aiModels.cliSetup.feedback.activatedSuccess'),
        },
      })
      onConnected?.(provider, statuses[provider])
    } catch (error) {
      if (!mountedRef.current) return
      updateRuntime(provider, {
        activating: false,
        error: humanizeProviderError(error, t),
      })
    }
  }, [client, onConnected, runtimeByProvider, statuses, t, updateRuntime])

  function renderStatusBadge(status: CliSetupStatus, isDefault: boolean) {
    if (loading) {
      return (
        <span className="quick-setup__badge quick-setup__badge--neutral">
          {t('common.status.loading')}
        </span>
      )
    }
    if (status.installed && status.supported && status.authenticated) {
      return (
        <>
          <span className="quick-setup__badge quick-setup__badge--success">
            {t('settings.aiModels.cliSetup.badges.ready')}
          </span>
          {isDefault && (
            <span className="quick-setup__badge">
              {t('settings.aiModels.cliSetup.badges.defaultInUse')}
            </span>
          )}
        </>
      )
    }
    if (status.installed && !status.supported) {
      return (
        <span className="quick-setup__badge quick-setup__badge--warning">
          {t('settings.aiModels.cliSetup.badges.needsUpdate')}
        </span>
      )
    }
    if (status.installed && !status.authenticated) {
      return (
        <span className="quick-setup__badge quick-setup__badge--warning">
          {t('settings.aiModels.cliSetup.badges.needsLogin')}
        </span>
      )
    }
    return (
      <span className="quick-setup__badge quick-setup__badge--neutral">
        {t('settings.aiModels.cliSetup.badges.notInstalled')}
      </span>
    )
  }

  return (
    <div className="cli-setup" data-testid="subscription-cli-cards">
      {!singleProvider && (
        <div className="cli-setup__toolbar">
          <button
            type="button"
            className="orin-glass-button"
            data-testid="cli-setup-refresh-all"
            disabled={refreshing || loading}
            onClick={() => void loadStatuses(true)}
          >
            {refreshing
              ? t('settings.aiModels.cliSetup.checking')
              : t('settings.aiModels.cliSetup.checkAgain')}
          </button>
        </div>
      )}

      <div className="cli-setup__list">
        {visibleProviders.map((provider) => {
          const status = statuses[provider]
          const rt = runtimeByProvider[provider]
          const copy = PROVIDER_COPY[provider]
          const isReady = status.installed && status.supported && status.authenticated
          const isDefault = activeDefaultProvider === status.orin_provider
          const isBusy =
            rt.phase === 'installing' ||
            rt.phase === 'starting_login' ||
            rt.phase === 'completing_code'

          const showPrimaryInstallOrLogin =
            !isReady &&
            rt.phase !== 'waiting_browser' &&
            rt.phase !== 'waiting_code' &&
            rt.phase !== 'manual_download'

          return (
            <article
              key={provider}
              className={`cli-setup-card${isReady ? ' is-ready' : ''}${compact ? ' cli-setup-card--compact' : ''}`}
              data-testid={`onboarding-cli-${provider}`}
            >
              <div className="cli-setup-card__head">
                <div className="cli-setup-card__identity">
                  <div className="cli-setup-card__title-row">
                    <h4 className="cli-setup-card__name">{t(copy.nameKey)}</h4>
                    {renderStatusBadge(status, isDefault)}
                  </div>
                  <p className="cli-setup-card__desc">{t(copy.descKey)}</p>
                  {isReady && status.email && (
                    <p className="cli-setup-card__email">
                      {t('settings.aiModels.cliSetup.feedback.connectedAccount', {
                        email: status.email,
                      })}
                    </p>
                  )}
                </div>

                <div className="cli-setup-card__actions">
                  {showPrimaryInstallOrLogin && (
                    <button
                      type="button"
                      className="orin-glass-button orin-glass-button--primary"
                      data-testid={`cli-setup-action-${provider}`}
                      disabled={isBusy || loading}
                      onClick={() => void handlePrimaryAction(provider)}
                    >
                      {!status.installed || !status.supported
                        ? status.can_auto_install
                          ? t('settings.aiModels.cliSetup.actions.installAndConnect')
                          : t('settings.aiModels.cliSetup.actions.downloadAndConnect')
                        : t('settings.aiModels.cliSetup.actions.signIn')}
                    </button>
                  )}

                  {isReady && onSelectDefault && !isDefault && (
                    <button
                      type="button"
                      className="orin-glass-button orin-glass-button--primary"
                      data-testid={`cli-setup-default-${provider}`}
                      onClick={() =>
                        onSelectDefault(
                          status.orin_provider,
                          getDefaultRecommendedModelId(status.orin_provider),
                        )
                      }
                    >
                      {t('settings.aiModels.cliSetup.actions.useAsDefault')}
                    </button>
                  )}

                  {isReady && (
                    <>
                      <button
                        type="button"
                        className="orin-glass-button"
                        data-testid={`cli-setup-test-${provider}`}
                        disabled={rt.testing}
                        onClick={() => void handleTestConnection(provider)}
                      >
                        {rt.testing
                          ? t('settings.aiModels.cliSetup.actions.testingConnection')
                          : t('settings.aiModels.cliSetup.actions.testConnection')}
                      </button>
                      <button
                        type="button"
                        className="cli-setup-card__subtle-btn"
                        data-testid={`cli-setup-reconnect-${provider}`}
                        disabled={isBusy}
                        onClick={() => void startLoginFlow(provider)}
                      >
                        {t('settings.aiModels.cliSetup.actions.reconnect')}
                      </button>
                    </>
                  )}
                </div>
              </div>

              {rt.phase === 'installing' && (
                <div
                  className="cli-setup-card__progress"
                  role="status"
                  data-testid={`cli-setup-progress-${provider}`}
                >
                  <span className="cli-setup-card__spinner" aria-hidden="true" />
                  <span>{t('settings.aiModels.cliSetup.steps.installingStep')}</span>
                </div>
              )}

              {rt.phase === 'starting_login' && (
                <div
                  className="cli-setup-card__progress"
                  role="status"
                  data-testid={`cli-setup-progress-${provider}`}
                >
                  <span className="cli-setup-card__spinner" aria-hidden="true" />
                  <span>{t('settings.aiModels.cliSetup.steps.openingLoginStep')}</span>
                </div>
              )}

              {rt.phase === 'manual_download' && (
                <div
                  className="quick-setup__banner quick-setup__banner--info"
                  role="status"
                  data-testid={`cli-setup-manual-download-${provider}`}
                >
                  <span>{t('settings.aiModels.cliSetup.steps.manualDownloadGuide')}</span>
                  <div className="quick-setup__actions">
                    <a
                      className="quick-setup__ext-link"
                      href={status.download_url || 'https://antigravity.google'}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      {t('settings.aiModels.cliSetup.actions.officialGuide')}
                    </a>
                    <button
                      type="button"
                      className="orin-glass-button orin-glass-button--primary"
                      data-testid={`cli-setup-recheck-${provider}`}
                      disabled={refreshing}
                      onClick={() => void handleRecheckAfterManualDownload(provider)}
                    >
                      {refreshing
                        ? t('settings.aiModels.cliSetup.checking')
                        : t('settings.aiModels.cliSetup.actions.alreadyInstalledCheck')}
                    </button>
                  </div>
                </div>
              )}

              {rt.phase === 'waiting_browser' && (
                <div
                  className="cli-setup-card__progress"
                  role="status"
                  data-testid={`cli-setup-waiting-browser-${provider}`}
                >
                  <span className="cli-setup-card__spinner" aria-hidden="true" />
                  <span>{t('settings.aiModels.cliSetup.steps.waitingBrowser')}</span>
                  <div className="quick-setup__actions">
                    {rt.authUrl && (
                      <a
                        className="quick-setup__ext-link"
                        href={rt.authUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        data-testid={`cli-login-open-link-${provider}`}
                      >
                        {t('settings.aiModels.cliSetup.actions.openLoginPage')}
                      </a>
                    )}
                    <button
                      type="button"
                      className="cli-setup-card__subtle-btn"
                      data-testid={`cli-login-cancel-${provider}`}
                      onClick={() => void handleCancelLogin(provider)}
                    >
                      {t('settings.aiModels.cliSetup.actions.cancel')}
                    </button>
                  </div>
                </div>
              )}

              {(rt.phase === 'waiting_code' || rt.phase === 'completing_code') && (
                <div
                  className="cli-setup-card__code-box"
                  data-testid={`cli-login-code-box-${provider}`}
                  {...protectedSurface}
                >
                  <label
                    className="quick-setup__label"
                    htmlFor={`cli-login-code-${provider}`}
                  >
                    {t('settings.aiModels.cliSetup.steps.pasteCodeLabel')}
                  </label>
                  {rt.authUrl && (
                    <div>
                      <a
                        className="quick-setup__ext-link"
                        href={rt.authUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        data-testid={`cli-login-open-link-${provider}`}
                      >
                        {t('settings.aiModels.cliSetup.actions.openLoginPage')}
                      </a>
                    </div>
                  )}
                  <div className="quick-setup__key-row">
                    <input
                      id={`cli-login-code-${provider}`}
                      type="text"
                      className="quick-setup__input"
                      data-testid={`cli-login-code-input-${provider}`}
                      autoComplete="off"
                      value={rt.codeInput}
                      placeholder={t('settings.aiModels.cliSetup.steps.pasteCodePlaceholder')}
                      onChange={(event) =>
                        updateRuntime(provider, { codeInput: event.target.value, error: null })
                      }
                    />
                    <button
                      type="button"
                      className="orin-glass-button orin-glass-button--primary"
                      data-testid={`cli-login-complete-${provider}`}
                      disabled={rt.phase === 'completing_code'}
                      onClick={() => void handleCompleteCode(provider)}
                    >
                      {rt.phase === 'completing_code'
                        ? t('settings.aiModels.cliSetup.actions.confirmingCode')
                        : t('settings.aiModels.cliSetup.actions.confirmCode')}
                    </button>
                    <button
                      type="button"
                      className="cli-setup-card__subtle-btn"
                      data-testid={`cli-login-cancel-${provider}`}
                      disabled={rt.phase === 'completing_code'}
                      onClick={() => void handleCancelLogin(provider)}
                    >
                      {t('settings.aiModels.cliSetup.actions.cancel')}
                    </button>
                  </div>
                </div>
              )}

              {isReady &&
                provider === 'google-antigravity' &&
                showAntigravityActivation &&
                !rt.activated && (
                  <div
                    className="cli-setup-card__terms"
                    data-testid="cli-setup-agy-activation"
                  >
                    <input
                      id="cli-setup-agy-terms-checkbox"
                      type="checkbox"
                      data-testid="cli-setup-agy-terms"
                      checked={rt.riskAck}
                      onChange={(event) =>
                        updateRuntime(provider, { riskAck: event.target.checked, error: null })
                      }
                    />
                    <div className="quick-setup__panel">
                      <label htmlFor="cli-setup-agy-terms-checkbox">
                        {t('settings.aiModels.cliSetup.steps.antigravityTermsAck')}
                      </label>
                      <div>
                        <button
                          type="button"
                          className="orin-glass-button orin-glass-button--primary"
                          data-testid="cli-setup-activate-google-antigravity"
                          disabled={!rt.riskAck || rt.activating}
                          onClick={() => void handleActivateAntigravity()}
                        >
                          {rt.activating
                            ? t('settings.aiModels.cliSetup.actions.activating')
                            : t('settings.aiModels.cliSetup.actions.activateAndUse')}
                        </button>
                      </div>
                    </div>
                  </div>
                )}

              {rt.testFeedback && (
                <div
                  className={`quick-setup__banner ${
                    rt.testFeedback.ok
                      ? 'quick-setup__banner--success'
                      : 'quick-setup__banner--error'
                  }`}
                  role={rt.testFeedback.ok ? 'status' : 'alert'}
                  data-testid={`cli-setup-test-result-${provider}`}
                >
                  <span>{rt.testFeedback.message}</span>
                </div>
              )}

              {rt.error && (
                <div
                  className="quick-setup__banner quick-setup__banner--error"
                  role="alert"
                  data-testid={`cli-setup-error-${provider}`}
                >
                  <span>{rt.error}</span>
                  <div className="quick-setup__actions">
                    {rt.installResult?.error_code === 'npm_not_found' && (
                      <a
                        className="quick-setup__ext-link"
                        href="https://nodejs.org/"
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        {t('settings.aiModels.cliSetup.actions.downloadNode')}
                      </a>
                    )}
                    {rt.installResult && rt.installResult.error_code !== 'npm_not_found' && (
                      <a
                        className="quick-setup__ext-link"
                        href={rt.installResult.fallback_url || status.download_url}
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        {t('settings.aiModels.cliSetup.actions.officialGuide')}
                      </a>
                    )}
                    <button
                      type="button"
                      className="orin-glass-button"
                      data-testid={`cli-setup-retry-${provider}`}
                      onClick={() => void handlePrimaryAction(provider)}
                    >
                      {t('settings.aiModels.cliSetup.actions.retry')}
                    </button>
                  </div>
                </div>
              )}

              {rt.installResult && (rt.installResult.manual_command || status.manual_install_command) && (
                <details className="cli-setup-card__manual">
                  <summary>{t('settings.aiModels.cliSetup.actions.manualCommandToggle')}</summary>
                  <code>{rt.installResult.manual_command || status.manual_install_command}</code>
                </details>
              )}
            </article>
          )
        })}
      </div>
    </div>
  )
}
