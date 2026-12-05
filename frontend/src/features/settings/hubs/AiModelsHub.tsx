import { useMemo } from 'react'
import { createBrowserApiClient } from '../../../api/client'
import { useI18n } from '../../../i18n'
import { MediaModelsSetting } from '../../providers/MediaModelsSetting'
import { ProvidersSection } from '../../providers/ProvidersSection'
import { VisionModelSetting } from '../../providers/VisionModelSetting'
import { QuotaAndEffortSection } from '../QuotaAndEffortSection'
import { WebSearchSection } from '../WebSearchSection'
import type { SettingsHubSectionProps } from './GeneralHub'
import { SettingsAccordion } from './SettingsAccordion'

export function AiModelsHub({
  client,
  highlightedAnchor,
  accordionSignals,
  expandedAccordions,
}: SettingsHubSectionProps) {
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const { t } = useI18n()

  return (
    <div className="unified-hub" data-testid="settings-hub-ai-models">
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
