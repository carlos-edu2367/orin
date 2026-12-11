import { useEffect, useMemo, useState } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { getOrinPcStatus, type OrinPcResolution } from '../../api/orinPc'
import { useI18n } from '../../i18n'
import { PcScreen, type PcScreenRfbFactory } from './PcScreen'

export type OrinPcScreenPageProps = {
  client?: ApiClient
  rfbFactory?: PcScreenRfbFactory
}

/**
 * Standalone full-viewport Orin PC screen mounted outside WorkspaceShell (`/orin-pc/screen`).
 * Designed for screen-sharing in meetings without exposing chats or workspace navigation.
 */
export function OrinPcScreenPage({ client, rfbFactory }: OrinPcScreenPageProps) {
  const { t } = useI18n()
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const [resolution, setResolution] = useState<OrinPcResolution>('fit')

  useEffect(() => {
    document.title = t('orinPc.standalone.title')
    const controller = new AbortController()
    void getOrinPcStatus(apiClient, controller.signal)
      .then((status) => {
        if (!controller.signal.aborted) {
          setResolution(status.settings.resolution)
        }
      })
      .catch(() => undefined)
    return () => controller.abort()
  }, [apiClient, t])

  return (
    <main
      className="orin-pc-standalone"
      data-testid="orin-pc-standalone-page"
      aria-label={t('orinPc.standalone.title')}
    >
      <PcScreen
        client={apiClient}
        active
        standalone
        showStatusPill
        resolution={resolution}
        rfbFactory={rfbFactory}
      />
    </main>
  )
}
