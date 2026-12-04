import { useMemo } from 'react'
import { createBrowserApiClient } from '../../../api/client'
import { useSession } from '../../../app/useSession'
import { useI18n } from '../../../i18n'
import { DiscordConnectionPanel } from '../../mcp/DiscordConnectionPanel'
import {
  DevicesAndKeysSection,
  MobileApkCompatibilityCard,
} from '../DevicesAndKeysSection'
import type { SettingsHubSectionProps } from './GeneralHub'

export function ChannelsMobileHub({ client, highlightedAnchor }: SettingsHubSectionProps) {
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const session = useSession()
  const { t } = useI18n()

  return (
    <div className="unified-hub" data-testid="settings-hub-channels-mobile">
      <section
        id="section-mobile-devices"
        className={`unified-hub__section${highlightedAnchor === 'mobile-devices' ? ' is-highlighted' : ''}`}
      >
        {session.capabilities.user_admin ? (
          <DevicesAndKeysSection client={apiClient} />
        ) : (
          <>
            <div
              className="unified-hub__card orin-glass-card"
              data-testid="mobile-local-mode-card"
            >
              <div className="unified-hub__card-head">
                <h3>{t('settings.channelsMobile.mobileTitle')}</h3>
                <p>{t('settings.channelsMobile.mobileDescription')}</p>
              </div>
              <p className="unified-hub__hint">{t('settings.channelsMobile.pairedDevicesEmpty')}</p>
              <p className="unified-hub__hint">
                {t('settings.privacyServer.serverAdminDescription')}
              </p>
            </div>
            <MobileApkCompatibilityCard client={apiClient} />
          </>
        )}
      </section>

      <section
        id="section-discord"
        className={`unified-hub__section${highlightedAnchor === 'discord' ? ' is-highlighted' : ''}`}
        aria-labelledby="channels-discord-heading"
      >
        <div className="unified-hub__card-head">
          <h3 id="channels-discord-heading">{t('settings.channelsMobile.discordTitle')}</h3>
          <p>{t('settings.channelsMobile.discordDescription')}</p>
        </div>
        <DiscordConnectionPanel client={apiClient} variant="card" />
      </section>
    </div>
  )
}
