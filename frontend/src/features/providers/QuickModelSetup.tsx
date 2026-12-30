import { useId, useMemo, useState } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import {
  configureProvider,
  testOllamaConnection,
  type CliSetupProviderId,
  type CliSetupStatus,
  type ProviderName,
} from '../../api/providers'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import { useI18n, type TranslationKey } from '../../i18n'
import { humanizeProviderError } from './recommendedModels'
import { SubscriptionCliCards } from './SubscriptionCliCards'
import './cliSetup.css'

export type QuickSetupIntent = 'subscription' | 'api' | 'local'

type ApiProviderId = 'openrouter' | 'openai' | 'anthropic' | 'nvidia'
type OtherLocalProviderId = 'omniroute' | 'opencode'

export type QuickModelSetupProps = {
  client?: ApiClient
  mode?: 'onboarding' | 'settings'
  initialIntent?: QuickSetupIntent
  activeDefaultProvider?: string
  initialCliStatuses?: CliSetupStatus[]
  onProviderConnected?: (provider: ProviderName) => void
  onSelectDefault?: (orinProvider: ProviderName, modelId?: string) => void
  onCliStatusesLoaded?: (statuses: CliSetupStatus[]) => void
}

const API_PROVIDERS: ReadonlyArray<{
  value: ApiProviderId
  label: string
  descriptionKey: TranslationKey
  keyUrl: string
  recommended?: boolean
}> = [
  {
    value: 'openrouter',
    label: 'OpenRouter',
    descriptionKey: 'onboarding.step2.providers.openrouter',
    keyUrl: 'https://openrouter.ai/keys',
    recommended: true,
  },
  {
    value: 'openai',
    label: 'OpenAI',
    descriptionKey: 'onboarding.step2.providers.openai',
    keyUrl: 'https://platform.openai.com/api-keys',
  },
  {
    value: 'anthropic',
    label: 'Anthropic',
    descriptionKey: 'onboarding.step2.providers.anthropic',
    keyUrl: 'https://console.anthropic.com/settings/keys',
  },
  {
    value: 'nvidia',
    label: 'NVIDIA',
    descriptionKey: 'onboarding.step2.providers.nvidia',
    keyUrl: 'https://build.nvidia.com/settings/api-keys',
  },
]

const OTHER_LOCAL_PROVIDERS: ReadonlyArray<{
  value: OtherLocalProviderId
  label: string
  descriptionKey: TranslationKey
  defaultUrl: string
}> = [
  {
    value: 'omniroute',
    label: 'OmniRoute',
    descriptionKey: 'onboarding.step2.providers.omniroute',
    defaultUrl: 'http://127.0.0.1:20128/v1',
  },
  {
    value: 'opencode',
    label: 'OpenCode',
    descriptionKey: 'onboarding.step2.providers.opencode',
    defaultUrl: 'http://127.0.0.1:4096',
  },
]

const OLLAMA_DEFAULT_URL = 'http://localhost:11434'
const OLLAMA_DOWNLOAD_URL = 'https://ollama.com/download'

export function QuickModelSetup({
  client: providedClient,
  mode = 'settings',
  initialIntent = 'subscription',
  activeDefaultProvider,
  initialCliStatuses,
  onProviderConnected,
  onSelectDefault,
  onCliStatusesLoaded,
}: QuickModelSetupProps) {
  const client = useMemo(() => providedClient ?? createBrowserApiClient(), [providedClient])
  const { t } = useI18n()
  const protectedSurface = useProtectedSurface()

  const apiKeyInputId = useId()
  const ollamaUrlInputId = useId()
  const otherLocalUrlInputId = useId()
  const otherLocalKeyInputId = useId()

  const [intent, setIntent] = useState<QuickSetupIntent>(initialIntent)

  // Path 2: API Key state
  const [selectedApiProvider, setSelectedApiProvider] = useState<ApiProviderId>('openrouter')
  const [apiKey, setApiKey] = useState('')
  const [showKey, setShowKey] = useState(false)
  const [apiPending, setApiPending] = useState(false)
  const [apiSuccess, setApiSuccess] = useState<string | null>(null)
  const [apiError, setApiError] = useState<string | null>(null)

  // Path 3: Local (Ollama + other local options)
  const [ollamaUrl, setOllamaUrl] = useState(OLLAMA_DEFAULT_URL)
  const [ollamaPending, setOllamaPending] = useState(false)
  const [ollamaSuccess, setOllamaSuccess] = useState<string | null>(null)
  const [ollamaNotFound, setOllamaNotFound] = useState(false)

  const [otherLocalOpen, setOtherLocalOpen] = useState(false)
  const [otherLocalProvider, setOtherLocalProvider] = useState<OtherLocalProviderId>('omniroute')
  const [otherLocalUrl, setOtherLocalUrl] = useState('http://127.0.0.1:20128/v1')
  const [otherLocalKey, setOtherLocalKey] = useState('')
  const [otherLocalPending, setOtherLocalPending] = useState(false)
  const [otherLocalSuccess, setOtherLocalSuccess] = useState<string | null>(null)
  const [otherLocalError, setOtherLocalError] = useState<string | null>(null)

  const selectedApiMeta = useMemo(
    () => API_PROVIDERS.find((p) => p.value === selectedApiProvider) ?? API_PROVIDERS[0],
    [selectedApiProvider],
  )

  const selectedOtherLocalMeta = useMemo(
    () =>
      OTHER_LOCAL_PROVIDERS.find((p) => p.value === otherLocalProvider) ?? OTHER_LOCAL_PROVIDERS[0],
    [otherLocalProvider],
  )

  function handleCliConnected(_provider: CliSetupProviderId, status: CliSetupStatus) {
    onProviderConnected?.(status.orin_provider)
  }

  async function handleConnectApiProvider() {
    const trimmedKey = apiKey.trim()
    if (!trimmedKey) {
      setApiSuccess(null)
      setApiError(t('onboarding.errors.emptyApiKey'))
      return
    }
    setApiPending(true)
    setApiError(null)
    setApiSuccess(null)
    try {
      await configureProvider(client, selectedApiProvider as ProviderName, {
        apiKey: trimmedKey,
        enabled: true,
      })
      setApiSuccess(
        t('settings.aiModels.quickSetup.api.connectedSuccess', {
          provider: selectedApiMeta.label,
        }),
      )
      onProviderConnected?.(selectedApiProvider as ProviderName)
    } catch (error) {
      setApiError(humanizeProviderError(error, t))
    } finally {
      setApiPending(false)
    }
  }

  async function handleTestAndConnectOllama() {
    const trimmedUrl = ollamaUrl.trim() || OLLAMA_DEFAULT_URL
    if (!/^https?:\/\//i.test(trimmedUrl)) {
      setOllamaSuccess(null)
      setOllamaNotFound(true)
      return
    }
    setOllamaPending(true)
    setOllamaNotFound(false)
    setOllamaSuccess(null)
    try {
      const testResult = await testOllamaConnection(client, {
        apiKey: '',
        baseUrl: trimmedUrl,
      })
      await configureProvider(client, 'ollama', {
        apiKey: '',
        baseUrl: trimmedUrl,
        enabled: true,
      })
      const count = testResult.models_available
      setOllamaSuccess(
        typeof count === 'number' && count > 0
          ? t('settings.aiModels.quickSetup.local.ollamaConnected', { count })
          : t('settings.aiModels.quickSetup.local.ollamaConnectedSimple'),
      )
      onProviderConnected?.('ollama')
    } catch {
      setOllamaNotFound(true)
    } finally {
      setOllamaPending(false)
    }
  }

  function handleSelectOtherLocal(next: OtherLocalProviderId) {
    setOtherLocalProvider(next)
    const meta = OTHER_LOCAL_PROVIDERS.find((item) => item.value === next)
    if (meta) setOtherLocalUrl(meta.defaultUrl)
    setOtherLocalError(null)
    setOtherLocalSuccess(null)
  }

  async function handleConnectOtherLocal() {
    const trimmedUrl = otherLocalUrl.trim()
    if (!trimmedUrl || !/^https?:\/\//i.test(trimmedUrl)) {
      setOtherLocalSuccess(null)
      setOtherLocalError(t('onboarding.errors.providerUnreachable'))
      return
    }
    setOtherLocalPending(true)
    setOtherLocalError(null)
    setOtherLocalSuccess(null)
    try {
      await configureProvider(client, otherLocalProvider as ProviderName, {
        apiKey: otherLocalKey.trim(),
        baseUrl: trimmedUrl,
        enabled: true,
      })
      setOtherLocalSuccess(
        t('settings.aiModels.quickSetup.api.connectedSuccess', {
          provider: selectedOtherLocalMeta.label,
        }),
      )
      onProviderConnected?.(otherLocalProvider as ProviderName)
    } catch (error) {
      setOtherLocalError(humanizeProviderError(error, t))
    } finally {
      setOtherLocalPending(false)
    }
  }

  return (
    <div className="quick-setup" data-testid="quick-model-setup">
      {mode === 'settings' && (
        <div className="quick-setup__header">
          <h3 className="quick-setup__title">{t('settings.aiModels.quickSetup.title')}</h3>
          <p className="quick-setup__subtitle">{t('settings.aiModels.quickSetup.subtitle')}</p>
        </div>
      )}

      <div
        className="quick-setup__tabs"
        role="tablist"
        aria-label={t('settings.aiModels.quickSetup.tabsAriaLabel')}
        data-testid="setup-intent-tabs"
      >
        <button
          type="button"
          role="tab"
          aria-selected={intent === 'subscription'}
          className={`quick-setup__tab${intent === 'subscription' ? ' is-selected' : ''}`}
          data-testid="setup-intent-subscription"
          onClick={() => setIntent('subscription')}
        >
          <span className="quick-setup__tab-top">
            <span className="quick-setup__tab-title">
              {t('settings.aiModels.quickSetup.paths.subscription.title')}
            </span>
            <span className="quick-setup__badge">
              {t('settings.aiModels.quickSetup.paths.subscription.badge')}
            </span>
          </span>
          <span className="quick-setup__tab-desc">
            {t('settings.aiModels.quickSetup.paths.subscription.subtitle')}
          </span>
        </button>

        <button
          type="button"
          role="tab"
          aria-selected={intent === 'api'}
          className={`quick-setup__tab${intent === 'api' ? ' is-selected' : ''}`}
          data-testid="setup-intent-api"
          onClick={() => setIntent('api')}
        >
          <span className="quick-setup__tab-top">
            <span className="quick-setup__tab-title">
              {t('settings.aiModels.quickSetup.paths.api.title')}
            </span>
          </span>
          <span className="quick-setup__tab-desc">
            {t('settings.aiModels.quickSetup.paths.api.subtitle')}
          </span>
        </button>

        <button
          type="button"
          role="tab"
          aria-selected={intent === 'local'}
          className={`quick-setup__tab${intent === 'local' ? ' is-selected' : ''}`}
          data-testid="setup-intent-local"
          onClick={() => setIntent('local')}
        >
          <span className="quick-setup__tab-top">
            <span className="quick-setup__tab-title">
              {t('settings.aiModels.quickSetup.paths.local.title')}
            </span>
            <span className="quick-setup__badge quick-setup__badge--success">
              {t('settings.aiModels.quickSetup.paths.local.badge')}
            </span>
          </span>
          <span className="quick-setup__tab-desc">
            {t('settings.aiModels.quickSetup.paths.local.subtitle')}
          </span>
        </button>
      </div>

      {/* Path 1: Existing subscription (Claude, Codex, Google Antigravity) */}
      {intent === 'subscription' && (
        <div
          className="quick-setup__panel"
          role="tabpanel"
          data-testid="setup-panel-subscription"
        >
          <SubscriptionCliCards
            client={client}
            compact={mode === 'onboarding'}
            activeDefaultProvider={activeDefaultProvider}
            initialStatuses={initialCliStatuses}
            onConnected={handleCliConnected}
            onSelectDefault={onSelectDefault}
            onStatusesLoaded={onCliStatusesLoaded}
          />
        </div>
      )}

      {/* Path 2: API Key (OpenRouter recommended + OpenAI, Anthropic, NVIDIA) */}
      {intent === 'api' && (
        <div
          className="quick-setup__card"
          role="tabpanel"
          data-testid="onboarding-api-key-card"
        >
          <div
            className="quick-setup__provider-grid"
            role="group"
            aria-label={t('onboarding.step2.providerPickerTitle')}
          >
            {API_PROVIDERS.map((provider) => {
              const selected = selectedApiProvider === provider.value
              return (
                <button
                  key={provider.value}
                  type="button"
                  className={`quick-setup__provider-chip${selected ? ' is-selected' : ''}`}
                  aria-pressed={selected}
                  data-testid={`onboarding-provider-${provider.value}`}
                  onClick={() => {
                    setSelectedApiProvider(provider.value)
                    setApiError(null)
                    setApiSuccess(null)
                  }}
                >
                  <span>{provider.label}</span>
                  {provider.recommended && (
                    <span className="quick-setup__badge">
                      {t('settings.aiModels.quickSetup.api.recommendedBadge')}
                    </span>
                  )}
                </button>
              )
            })}
          </div>

          <p className="quick-setup__subtitle">{t(selectedApiMeta.descriptionKey)}</p>

          <div className="quick-setup__steps">
            <div className="quick-setup__steps-row">
              <span>{t('settings.aiModels.quickSetup.api.step1')}</span>
              <a
                className="quick-setup__ext-link"
                href={selectedApiMeta.keyUrl}
                target="_blank"
                rel="noopener noreferrer"
                data-testid="onboarding-provider-key-link"
              >
                {t('settings.aiModels.quickSetup.api.openKeyPage')}
              </a>
            </div>
            <span>{t('settings.aiModels.quickSetup.api.step2')}</span>
          </div>

          <div className="quick-setup__field" {...protectedSurface}>
            <label className="quick-setup__label" htmlFor={apiKeyInputId}>
              {t('onboarding.step2.apiKeyLabel')}
            </label>
            <div className="quick-setup__key-row">
              <div className="quick-setup__key-wrap">
                <input
                  id={apiKeyInputId}
                  data-testid="onboarding-api-key-input"
                  type={showKey ? 'text' : 'password'}
                  className="quick-setup__input quick-setup__input--masked"
                  value={apiKey}
                  autoComplete="off"
                  placeholder={t('onboarding.step2.apiKeyPlaceholder')}
                  onChange={(event) => {
                    setApiKey(event.target.value)
                    setApiSuccess(null)
                    setApiError(null)
                  }}
                />
                <button
                  type="button"
                  className="quick-setup__key-toggle"
                  data-testid="onboarding-toggle-key-visibility"
                  aria-label={
                    showKey
                      ? t('onboarding.step2.hideApiKey')
                      : t('onboarding.step2.showApiKey')
                  }
                  aria-pressed={showKey}
                  onClick={() => setShowKey((prev) => !prev)}
                >
                  {showKey ? (
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                      <path
                        d="M3 3l18 18M10.58 10.58a2 2 0 102.83 2.83M9.88 5.09A10.94 10.94 0 0112 5c7 0 10 7 10 7a18.2 18.2 0 01-3.16 4.19M6.61 6.61A13.53 13.53 0 002 12s3 7 10 7a9.74 9.74 0 004.39-1.03"
                        stroke="currentColor"
                        strokeWidth="1.75"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      />
                    </svg>
                  ) : (
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                      <path
                        d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"
                        stroke="currentColor"
                        strokeWidth="1.75"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      />
                      <circle cx="12" cy="12" r="3" stroke="currentColor" strokeWidth="1.75" />
                    </svg>
                  )}
                </button>
              </div>
              <button
                type="button"
                className="orin-glass-button orin-glass-button--primary"
                data-testid="onboarding-connect-provider"
                disabled={apiPending}
                onClick={() => void handleConnectApiProvider()}
              >
                {apiPending
                  ? t('settings.aiModels.quickSetup.api.connecting')
                  : t('settings.aiModels.quickSetup.api.connectAndTest')}
              </button>
            </div>
          </div>

          {apiSuccess && (
            <div
              className="quick-setup__banner quick-setup__banner--success"
              role="status"
              data-testid="onboarding-connection-verified"
            >
              <span>{apiSuccess}</span>
            </div>
          )}

          {apiError && (
            <div
              className="quick-setup__banner quick-setup__banner--error"
              role="alert"
            >
              <span>{apiError}</span>
            </div>
          )}
        </div>
      )}

      {/* Path 3: Free on PC (Ollama + collapsible OmniRoute / OpenCode) */}
      {intent === 'local' && (
        <div
          className="quick-setup__panel"
          role="tabpanel"
          data-testid="setup-panel-local"
        >
          <p className="quick-setup__hardware-note">
            {t('settings.aiModels.quickSetup.local.hardwareNote')}
          </p>

          <div className="quick-setup__card" data-testid="quick-setup-ollama-card">
            <div className="quick-setup__card-head">
              <div>
                <h4 className="cli-setup-card__name">
                  {t('settings.aiModels.quickSetup.local.ollamaTitle')}
                </h4>
                <p className="cli-setup-card__desc">
                  {t('settings.aiModels.quickSetup.local.ollamaSubtitle')}
                </p>
              </div>
              <button
                type="button"
                className="orin-glass-button orin-glass-button--primary"
                data-testid="quick-setup-test-ollama"
                disabled={ollamaPending}
                onClick={() => void handleTestAndConnectOllama()}
              >
                {ollamaPending
                  ? t('settings.aiModels.quickSetup.local.ollamaTesting')
                  : t('settings.aiModels.quickSetup.local.ollamaTestButton')}
              </button>
            </div>

            <div className="quick-setup__field">
              <label className="quick-setup__label" htmlFor={ollamaUrlInputId}>
                {t('onboarding.step2.baseUrlLabel')}
              </label>
              <input
                id={ollamaUrlInputId}
                data-testid="onboarding-ollama-url"
                type="url"
                className="quick-setup__input"
                value={ollamaUrl}
                placeholder={t('onboarding.step2.baseUrlPlaceholder')}
                onChange={(event) => {
                  setOllamaUrl(event.target.value)
                  setOllamaSuccess(null)
                  setOllamaNotFound(false)
                }}
              />
            </div>

            {ollamaSuccess && (
              <div
                className="quick-setup__banner quick-setup__banner--success"
                role="status"
                data-testid="onboarding-connection-verified"
              >
                <span>{ollamaSuccess}</span>
              </div>
            )}

            {ollamaNotFound && (
              <div
                className="quick-setup__banner quick-setup__banner--error"
                role="alert"
                data-testid="quick-setup-ollama-error"
              >
                <span>{t('settings.aiModels.quickSetup.local.ollamaNotFound')}</span>
                <a
                  className="quick-setup__ext-link"
                  href={OLLAMA_DOWNLOAD_URL}
                  target="_blank"
                  rel="noopener noreferrer"
                  data-testid="quick-setup-ollama-download"
                >
                  {t('settings.aiModels.quickSetup.local.ollamaDownloadLink')}
                </a>
              </div>
            )}
          </div>

          {/* Collapsible Other local options (OmniRoute / OpenCode) */}
          <div
            className="quick-setup__disclosure"
            data-testid="onboarding-advanced-providers"
          >
            <button
              type="button"
              className="quick-setup__disclosure-trigger"
              aria-expanded={otherLocalOpen}
              data-testid="onboarding-advanced-toggle"
              onClick={() => setOtherLocalOpen((prev) => !prev)}
            >
              <span>{t('settings.aiModels.quickSetup.local.otherLocalToggle')}</span>
              <span aria-hidden="true">{otherLocalOpen ? '−' : '+'}</span>
            </button>

            {otherLocalOpen && (
              <div className="quick-setup__disclosure-body">
                <div className="quick-setup__provider-grid">
                  {OTHER_LOCAL_PROVIDERS.map((provider) => {
                    const selected = otherLocalProvider === provider.value
                    return (
                      <button
                        key={provider.value}
                        type="button"
                        className={`quick-setup__provider-chip${selected ? ' is-selected' : ''}`}
                        aria-pressed={selected}
                        data-testid={`onboarding-provider-${provider.value}`}
                        onClick={() => handleSelectOtherLocal(provider.value)}
                      >
                        <span>{provider.label}</span>
                      </button>
                    )
                  })}
                </div>

                <p className="quick-setup__subtitle">{t(selectedOtherLocalMeta.descriptionKey)}</p>

                <div className="quick-setup__field">
                  <label className="quick-setup__label" htmlFor={otherLocalUrlInputId}>
                    {t('onboarding.step2.baseUrlLabel')}
                  </label>
                  <input
                    id={otherLocalUrlInputId}
                    data-testid="onboarding-advanced-base-url"
                    type="url"
                    className="quick-setup__input"
                    value={otherLocalUrl}
                    onChange={(event) => {
                      setOtherLocalUrl(event.target.value)
                      setOtherLocalSuccess(null)
                      setOtherLocalError(null)
                    }}
                  />
                </div>

                <div className="quick-setup__field" {...protectedSurface}>
                  <label className="quick-setup__label" htmlFor={otherLocalKeyInputId}>
                    {t('onboarding.step2.apiKeyLabel')}
                  </label>
                  <input
                    id={otherLocalKeyInputId}
                    data-testid="onboarding-advanced-api-key"
                    type="password"
                    autoComplete="off"
                    className="quick-setup__input"
                    value={otherLocalKey}
                    placeholder={t('onboarding.step2.apiKeyPlaceholder')}
                    onChange={(event) => {
                      setOtherLocalKey(event.target.value)
                      setOtherLocalSuccess(null)
                      setOtherLocalError(null)
                    }}
                  />
                </div>

                <div className="quick-setup__actions">
                  <button
                    type="button"
                    className="orin-glass-button"
                    data-testid="onboarding-test-advanced"
                    disabled={otherLocalPending}
                    onClick={() => void handleConnectOtherLocal()}
                  >
                    {otherLocalPending
                      ? t('common.actions.testing')
                      : t('common.actions.test')}
                  </button>
                </div>

                {otherLocalSuccess && (
                  <div
                    className="quick-setup__banner quick-setup__banner--success"
                    role="status"
                    data-testid="onboarding-connection-verified"
                  >
                    <span>{otherLocalSuccess}</span>
                  </div>
                )}

                {otherLocalError && (
                  <div
                    className="quick-setup__banner quick-setup__banner--error"
                    role="alert"
                  >
                    <span>{otherLocalError}</span>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
