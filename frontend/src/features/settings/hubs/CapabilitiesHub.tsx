import { useMemo } from 'react'
import { createBrowserApiClient } from '../../../api/client'
import { useSession } from '../../../app/useSession'
import { useUserPreferences } from '../../../app/UserPreferencesContext'
import { useI18n } from '../../../i18n'
import { AgentsSection } from '../../codeSettings/AgentsSection'
import { HooksSection } from '../../codeSettings/HooksSection'
import { KeybindingsSection } from '../../codeSettings/KeybindingsSection'
import { McpScopesSection } from '../../codeSettings/McpScopesSection'
import { OutputStylesSection } from '../../codeSettings/OutputStylesSection'
import { McpSection } from '../../mcp/McpSection'
import { PluginsSection } from '../../plugins/PluginsSection'
import { SchedulesPage } from '../../schedules/SchedulesPage'
import { SkillsSection } from '../../skills/SkillsSection'
import { OrchestrationSection } from '../OrchestrationSection'
import type { SettingsHubSectionProps } from './GeneralHub'
import { SettingsAccordion } from './SettingsAccordion'

export function CapabilitiesHub({
  client,
  highlightedAnchor,
  accordionSignals,
  expandedAccordions,
}: SettingsHubSectionProps) {
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const session = useSession()
  const { resolvedExperienceMode } = useUserPreferences()
  const { t } = useI18n()

  return (
    <div className="unified-hub" data-testid="settings-hub-capabilities">
      <section
        id="section-skills"
        className={`unified-hub__section${highlightedAnchor === 'skills' ? ' is-highlighted' : ''}`}
      >
        <SkillsSection />
      </section>

      <section
        id="section-connections"
        className={`unified-hub__section${highlightedAnchor === 'connections' ? ' is-highlighted' : ''}`}
      >
        <McpSection client={apiClient} hideDiscord />
      </section>

      <section
        id="section-routines"
        className={`unified-hub__section${highlightedAnchor === 'routines' ? ' is-highlighted' : ''}`}
      >
        <SchedulesPage embedded />
      </section>

      <section
        id="section-plugins"
        className={`unified-hub__section${highlightedAnchor === 'plugins' ? ' is-highlighted' : ''}`}
      >
        <PluginsSection client={apiClient} />
      </section>

      <section
        id="section-developer-extensions"
        className={`unified-hub__section${highlightedAnchor === 'developer-extensions' ? ' is-highlighted' : ''}`}
      >
        <SettingsAccordion
          id="developer-extensions"
          title={t('settings.capabilities.developerToolsTitle')}
          description={t('settings.capabilities.developerToolsDescription')}
          defaultOpen={resolvedExperienceMode === 'developer'}
          openSignal={accordionSignals?.['developer-extensions'] ?? 0}
          forceOpen={Boolean(expandedAccordions?.has('developer-extensions'))}
          testId="accordion-developer-extensions"
        >
          <div className="unified-hub__accordion-stack">
            <div id="section-orchestration">
              <OrchestrationSection client={apiClient} />
            </div>
            {session.capabilities.host_folders && (
              <>
                <div id="section-agents">
                  <AgentsSection client={apiClient} />
                </div>
                <div id="section-hooks">
                  <HooksSection />
                </div>
                <div id="section-mcp-scopes">
                  <McpScopesSection />
                </div>
                <div id="section-output-styles">
                  <OutputStylesSection />
                </div>
                <div id="section-keybindings">
                  <KeybindingsSection />
                </div>
              </>
            )}
          </div>
        </SettingsAccordion>
      </section>
    </div>
  )
}
