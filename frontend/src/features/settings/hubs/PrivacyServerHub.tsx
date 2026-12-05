import { useMemo } from 'react'
import { createBrowserApiClient } from '../../../api/client'
import { useSession } from '../../../app/useSession'
import { PermissionsSection } from '../../codeSettings/PermissionsSection'
import { TrustedFoldersSection } from '../../codeSettings/TrustedFoldersSection'
import { UsersSection } from '../../users/UsersSection'
import { BrowserSection } from '../BrowserSection'
import { WorkspaceSection } from '../WorkspaceSection'
import type { SettingsHubSectionProps } from './GeneralHub'

export function PrivacyServerHub({ client, highlightedAnchor }: SettingsHubSectionProps) {
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const session = useSession()
  const canManageUsers = Boolean(session.isAdmin && session.capabilities.user_admin)

  return (
    <div className="unified-hub" data-testid="settings-hub-privacy-server">
      {session.capabilities.host_folders && (
        <section
          id="section-permissions"
          className={`unified-hub__section${highlightedAnchor === 'permissions' ? ' is-highlighted' : ''}`}
        >
          <PermissionsSection />
        </section>
      )}

      <section
        id="section-files-folders"
        className={`unified-hub__section${highlightedAnchor === 'files-folders' ? ' is-highlighted' : ''}`}
      >
        <WorkspaceSection />
        {session.capabilities.host_folders && (
          <div id="section-trusted-folders">
            <TrustedFoldersSection />
          </div>
        )}
      </section>

      <section
        id="section-browser"
        className={`unified-hub__section${highlightedAnchor === 'browser' ? ' is-highlighted' : ''}`}
      >
        <BrowserSection client={apiClient} />
      </section>

      {canManageUsers && (
        <section
          id="section-people-pool"
          className={`unified-hub__section${highlightedAnchor === 'people-pool' ? ' is-highlighted' : ''}`}
          data-testid="privacy-server-people-pool"
        >
          <UsersSection client={apiClient} />
        </section>
      )}
    </div>
  )
}
