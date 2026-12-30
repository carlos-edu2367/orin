import { useCallback, useEffect, useMemo, useState } from 'react'
import { createBrowserApiClient } from '../../../api/client'
import {
  getAllCliSetupStatus,
  getOnboardingStatus,
  testCliProvider,
  type CliSetupStatus,
  type OnboardingStatus,
  type ProviderName,
} from '../../../api/providers'
import { customProviderLabel } from '../../../api/customProviders'
import { useI18n } from '../../../i18n'
import { MediaModelsSetting } from '../../providers/MediaModelsSetting'
import { ProvidersSection } from '../../providers/ProvidersSection'
import { QuickModelSetup } from '../../providers/QuickModelSetup'
import { humanizeCliDiagnosis } from '../../providers/recommendedModels'
import { VisionModelSetting } from '../../providers/VisionModelSetting'
import { QuotaAndEffortSection } from '../QuotaAndEffortSection'
import { WebSearchSection } from '../WebSearchSection'
import type { SettingsHubSectionProps } from './GeneralHub'
import { SettingsAccordion } from './SettingsAccordion'

function safeReadStorage(key: string): string {
  try {
    return typeof window !== 'undefined' && window.localStorage
      ? (window.localStorage.getItem(key) ?? '')
      : ''
  } catch {
    return ''
  }
}

function safeWriteStorage(key: string, value: string): void {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(key, value)
    }
  } catch {
    // Ignore storage errors in restricted environments
  }
}

const PROVIDER_SHORT_LABELS: Record<string, string> = {
  openai: 'OpenAI',
  'openai-codex': 'ChatGPT / Codex',
  'google-antigravity': 'Google Antigravity',
  anthropic: 'Anthropic',
  openrouter: 'OpenRouter',
  nvidia: 'NVIDIA',
  ollama: 'Ollama',
  omniroute: 'OmniRoute',
  opencode: 'OpenCode',
  'claude-cli': 'Claude',
}

export function AiModelsHub({
  client,
  highlightedAnchor,
  accordionSignals,
  expandedAccordions,
}: SettingsHubSectionProps) {
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const { t } = useI18n()

  const [onboardingStatus, setOnboardingStatus] = useState<OnboardingStatus | null>(null)
  const [cliStatuses, setCliStatuses] = useState<CliSetupStatus[] | null>(null)
  const [activeDefaultProvider, setActiveDefaultProvider] = useState<string>(() =>
    safeReadStorage('agentos.provider'),
  )
  const [testingSummary, setTestingSummary] = useState(false)
  const [summaryTestResult, setSummaryTestResult] = useState<{
    ok: boolean
    message: string
  } | null>(null)

  const refreshSummary = useCallback(
    async (signal?: AbortSignal) => {
      const [statusRes, cliRes] = await Promise.allSettled([
        getOnboardingStatus(apiClient, signal),
        getAllCliSetupStatus(apiClient, { signal }),
      ])
      if (signal?.aborted) return
      if (statusRes.status === 'fulfilled') {
        setOnboardingStatus(statusRes.value)
      }
      if (cliRes.status === 'fulfilled') {
        setCliStatuses(cliRes.value)
      }
    },
    [apiClient],
  )

  useEffect(() => {
    const controller = new AbortController()
    void Promise.allSettled([
      getOnboardingStatus(apiClient, controller.signal),
      getAllCliSetupStatus(apiClient, { signal: controller.signal }),
    ]).then(([statusRes, cliRes]) => {
      if (controller.signal.aborted) return
      if (statusRes.status === 'fulfilled') {
        setOnboardingStatus(statusRes.value)
      }
      if (cliRes.status === 'fulfilled') {
        setCliStatuses(cliRes.value)
      }
    })
    return () => controller.abort()
  }, [apiClient])

  const workingConnections = useMemo(() => {
    const items: Array<{ id: string; label: string; detail?: string | null }> = []
    if (onboardingStatus?.shared_pool_available) {
      items.push({
        id: 'shared-pool',
        label: t('settings.aiModels.status.sharedPoolChip'),
      })
    }
    const seenIds = new Set<string>()
    for (const cli of cliStatuses ?? []) {
      if (cli.installed && cli.supported && cli.authenticated) {
        seenIds.add(cli.provider)
        items.push({
          id: cli.provider,
          label: PROVIDER_SHORT_LABELS[cli.provider] ?? cli.provider,
          detail: cli.email,
        })
      }
    }
    for (const provider of onboardingStatus?.configured_providers ?? []) {
      if (seenIds.has(provider)) continue
      seenIds.add(provider)
      items.push({
        id: provider,
        label: PROVIDER_SHORT_LABELS[provider] ?? customProviderLabel(provider),
      })
    }
    return items
  }, [cliStatuses, onboardingStatus, t])

  function handleSelectDefault(orinProvider: ProviderName, modelId?: string) {
    safeWriteStorage('agentos.provider', orinProvider)
    if (modelId) {
      safeWriteStorage('agentos.model', modelId)
    }
    setActiveDefaultProvider(orinProvider)
  }

  async function handleTestActiveConnections() {
    setTestingSummary(true)
    setSummaryTestResult(null)
    try {
      const readyClis = (cliStatuses ?? []).filter(
        (cli) => cli.installed && cli.supported && cli.authenticated,
      )
      if (readyClis.length > 0) {
        const result = await testCliProvider(apiClient, readyClis[0].provider)
        if (result.ok && result.connected) {
          setSummaryTestResult({
            ok: true,
            message: t('settings.aiModels.status.testAllOk'),
          })
        } else {
          setSummaryTestResult({
            ok: false,
            message: t('settings.aiModels.status.testNeedsAction', {
              detail: humanizeCliDiagnosis(result.diagnosis_code, t),
            }),
          })
        }
      } else {
        await refreshSummary()
        setSummaryTestResult({
          ok: true,
          message: t('settings.aiModels.status.testAllOk'),
        })
      }
    } catch {
      setSummaryTestResult({
        ok: false,
        message: t('settings.aiModels.errors.generic'),
      })
    } finally {
      setTestingSummary(false)
    }
  }

  const hasWorkingConnections = workingConnections.length > 0

  return (
    <div className="unified-hub" data-testid="settings-hub-ai-models">
      <section
        className="unified-hub__card orin-glass-card ai-status-summary"
        aria-labelledby="ai-status-summary-heading"
        data-testid="ai-status-summary"
      >
        <div className="ai-status-summary__head">
          <div className="unified-hub__card-head">
            <div className="unified-hub__title-row">
              <h3 id="ai-status-summary-heading">
                {hasWorkingConnections
                  ? t('settings.aiModels.status.title')
                  : t('settings.aiModels.status.emptyTitle')}
              </h3>
              <span
                className={`quick-setup__badge ${
                  hasWorkingConnections
                    ? 'quick-setup__badge--success'
                    : 'quick-setup__badge--warning'
                }`}
              >
                {hasWorkingConnections
                  ? t('settings.aiModels.status.workingLabel')
                  : t('settings.aiModels.status.needsSetupLabel')}
              </span>
            </div>
            <p>
              {hasWorkingConnections
                ? t('settings.aiModels.status.readySubtitle')
                : t('settings.aiModels.status.emptySubtitle')}
            </p>
          </div>

          {hasWorkingConnections && (
            <button
              type="button"
              className="orin-glass-button"
              data-testid="ai-status-test-btn"
              disabled={testingSummary}
              onClick={() => void handleTestActiveConnections()}
            >
              {testingSummary
                ? t('settings.aiModels.status.testingActive')
                : t('settings.aiModels.status.testActiveButton')}
            </button>
          )}
        </div>

        {hasWorkingConnections && (
          <div className="ai-status-summary__chips">
            {workingConnections.map((item) => (
              <span key={item.id} className="ai-status-summary__chip">
                <span className="ai-status-summary__chip-dot" aria-hidden="true" />
                <span>{item.label}</span>
                {item.detail && (
                  <span className="ai-status-summary__chip-detail">({item.detail})</span>
                )}
              </span>
            ))}
          </div>
        )}

        {summaryTestResult && (
          <div
            className={`quick-setup__banner ${
              summaryTestResult.ok
                ? 'quick-setup__banner--success'
                : 'quick-setup__banner--error'
            }`}
            role={summaryTestResult.ok ? 'status' : 'alert'}
            data-testid="ai-status-test-result"
          >
            <span>{summaryTestResult.message}</span>
          </div>
        )}
      </section>

      <section
        className="unified-hub__card orin-glass-card"
        data-testid="ai-quick-setup-section"
      >
        <QuickModelSetup
          client={apiClient}
          mode="settings"
          activeDefaultProvider={activeDefaultProvider}
          initialCliStatuses={cliStatuses ?? undefined}
          onProviderConnected={() => void refreshSummary()}
          onSelectDefault={handleSelectDefault}
          onCliStatusesLoaded={setCliStatuses}
        />
      </section>

      <section
        id="section-orin-auto"
        className={`unified-hub__card orin-glass-card unified-hub__hero-card${highlightedAnchor === 'orin-auto' ? ' is-highlighted' : ''}`}
        aria-labelledby="ai-orin-auto-heading"
        data-testid="orin-auto-card"
      >
        <div className="unified-hub__card-head">
          <div className="unified-hub__title-row">
            <h3 id="ai-orin-auto-heading">{t('header.modelPill.orinAuto')}</h3>
            <span className="unified-hub__badge">{t('common.status.recommended')}</span>
          </div>
          <p>{t('settings.aiModels.autoRoutingDescription')}</p>
        </div>
        <p className="unified-hub__hint">{t('settings.aiModels.routingDescription')}</p>
      </section>

      <section
        id="section-providers"
        className={`unified-hub__section${highlightedAnchor === 'providers' ? ' is-highlighted' : ''}`}
      >
        <ProvidersSection client={apiClient} hideMediaAndVision />
      </section>

      <section
        id="section-quota"
        className={`unified-hub__section${highlightedAnchor === 'quota' ? ' is-highlighted' : ''}`}
      >
        <QuotaAndEffortSection client={apiClient} />
      </section>

      <section
        id="section-web-search"
        className={`unified-hub__section${highlightedAnchor === 'web-search' ? ' is-highlighted' : ''}`}
      >
        <WebSearchSection client={apiClient} embedded />
      </section>

      <section
        id="section-advanced-models"
        className={`unified-hub__section${highlightedAnchor === 'advanced-models' ? ' is-highlighted' : ''}`}
      >
        <SettingsAccordion
          id="advanced-models"
          title={t('settings.aiModels.advancedAiTitle')}
          description={`${t('settings.aiModels.visionModelLabel')} · ${t('settings.aiModels.mediaModelsLabel')}`}
          defaultOpen={false}
          openSignal={accordionSignals?.['advanced-models'] ?? 0}
          forceOpen={Boolean(expandedAccordions?.has('advanced-models'))}
          testId="accordion-advanced-models"
        >
          <div className="unified-hub__accordion-stack">
            <VisionModelSetting client={apiClient} />
            <MediaModelsSetting client={apiClient} />
          </div>
        </SettingsAccordion>
      </section>
    </div>
  )
}
