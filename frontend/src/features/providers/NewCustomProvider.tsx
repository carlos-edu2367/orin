import { useMemo } from 'react'
import { readBrowserSessionBootstrap, type BrowserSessionBootstrap } from '../../api/browserSession'
import type { ApiClient } from '../../api/client'
import type { CustomProviderName } from '../../api/providers'
import { SettingsDrawer } from '../settings/SettingsDrawer'
import { CustomProviderSetup } from './CustomProviderSetup'

export function NewCustomProvider({ client, bootstrap, onSaved, onClose }: {
  client: ApiClient
  bootstrap?: BrowserSessionBootstrap
  onSaved: (provider: CustomProviderName, catalogOk: boolean) => void
  onClose: () => void
}) {
  const session = useMemo(() => bootstrap ?? readBrowserSessionBootstrap(document), [bootstrap])
  return (
    <SettingsDrawer title="Novo provedor personalizado" onClose={onClose}>
      <CustomProviderSetup client={client} bootstrap={session} onSaved={onSaved} />
    </SettingsDrawer>
  )
}
