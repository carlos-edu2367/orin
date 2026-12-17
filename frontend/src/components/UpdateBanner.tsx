import { useEffect, useState, type ReactNode } from 'react'
import { createBrowserApiClient, type ApiClient } from '../api/client'
import { getInstallationStatus, type InstallationStatus } from '../api/installation'
import { applyPreparedUpdate, type UpdateAttempt, type UpdateJobStatus } from '../api/updateJob'
import { useSession } from '../app/useSession'
import { formatMegabytes, useUpdateJob } from '../features/updates/useUpdateJob'
import { useI18n } from '../i18n'

export type DesktopUpdate = {
  currentVersion: string
  latestVersion: string
}

const DISMISSED_KEY = 'orin.update.dismissed-attempt'
const DISMISSED_SERVER_KEY = 'orin.update.dismissed-server-release'
const DISMISSED_RELEASE_KEY = 'orin.update.dismissed-release'

function readStorage(key: string): string | null {
  try { return window.localStorage.getItem(key) } catch { return null }
}
function writeStorage(key: string, value: string): void {
  try { window.localStorage.setItem(key, value) } catch { /* a private window just shows it again */ }
}

/** What the last activation did, worth telling once: it undid itself, failed, or worked. */
function attemptNotice(status: UpdateJobStatus | null, dismissed: string | null): { key: string; attempt: UpdateAttempt } | null {
  const attempt = status?.last_attempt
  if (!attempt) return null
  const key = attempt.at ?? `${attempt.status}:${attempt.version}`
  if (key === dismissed) return null
  if ((attempt.status === 'rolled_back' || attempt.status === 'failed') && attempt.version !== status?.current_version) return { key, attempt }
  if (attempt.status === 'updated' && attempt.version === status?.current_version) return { key, attempt }
  return null
}

/** Poll /healthz after triggering a web out-of-process restart and reload once the new runtime is back. */
export function scheduleReloadAfterRestart(): () => void {
  let cancelled = false
  let pollTimer: number | null = null
  const startTimer = window.setTimeout(() => {
    const check = async () => {
      if (cancelled) return
      try {
        const res = await fetch('/healthz', { cache: 'no-store' })
        if (!cancelled && res.ok) {
          window.location.reload()
          return
        }
      } catch {
        // Still restarting
      }
      if (!cancelled) {
        pollTimer = window.setTimeout(() => void check(), 2000)
      }
    }
    void check()
  }, 3500)
  return () => {
    cancelled = true
    window.clearTimeout(startTimer)
    if (pollTimer !== null) window.clearTimeout(pollTimer)
  }
}

/**
 * Unified update banner for Desktop Electron, local Web app, and Server admins:
 * - Desktop & local Web: discover a release, download in the background, and restart onto it.
 * - Server admins: notify when a newer release is available with link and upgrade hint.
 */
export function UpdateBanner({ client: providedClient }: { client?: ApiClient } = {}) {
  const { t } = useI18n()
  const session = useSession()
  const desktop = typeof window !== 'undefined' ? window.orinDesktop : undefined
  const canSelfUpdate = Boolean(desktop) || session.capabilities.ui_updater
  const canShowServerNotice = !desktop && !session.capabilities.ui_updater && session.isAdmin
  const [client] = useState(() => providedClient ?? createBrowserApiClient())
  const [announced, setAnnounced] = useState<{ currentVersion: string; latestVersion: string } | null>(null)
  const [serverInstall, setServerInstall] = useState<InstallationStatus | null>(null)
  const [restarting, setRestarting] = useState<'idle' | 'restarting' | 'failed'>('idle')
  const [dismissed, setDismissed] = useState<string | null>(() => readStorage(DISMISSED_KEY))
  const [dismissedServer, setDismissedServer] = useState<string | null>(() => readStorage(DISMISSED_SERVER_KEY))
  const [dismissedRelease, setDismissedRelease] = useState<string | null>(() => readStorage(DISMISSED_RELEASE_KEY))
  const [dismissedFailure, setDismissedFailure] = useState(false)
  const { status, start, requestFailed } = useUpdateJob(client, canSelfUpdate)

  useEffect(() => {
    if (!desktop) return undefined
    return desktop.onUpdateAvailable((candidate) => {
      if (!candidate || typeof candidate.currentVersion !== 'string' || typeof candidate.latestVersion !== 'string') return
      setAnnounced(candidate)
    })
  }, [desktop])

  // Web mode (local or server admin): query /v1/installation/status once on mount.
  useEffect(() => {
    if (desktop || (!canSelfUpdate && !canShowServerNotice)) return undefined
    const controller = new AbortController()
    void getInstallationStatus(client, controller.signal)
      .then((info) => {
        if (controller.signal.aborted) return
        if (canSelfUpdate) {
          if (info.installation_kind === 'installed' && info.update_available && info.latest_release) {
            setAnnounced({
              currentVersion: info.current_version,
              latestVersion: info.latest_release.version,
            })
          }
        } else if (canShowServerNotice && info.update_available && info.latest_release) {
          setServerInstall(info)
        }
      })
      .catch(() => {
        // Non-critical background check
      })
    return () => controller.abort()
  }, [client, desktop, canSelfUpdate, canShowServerNotice])

  useEffect(() => {
    if (desktop || restarting !== 'restarting') return undefined
    return scheduleReloadAfterRestart()
  }, [desktop, restarting])

  if (!canSelfUpdate && !canShowServerNotice) return null

  async function restart() {
    if (restarting === 'restarting') return
    setRestarting('restarting')
    if (desktop?.applyUpdate) {
      const started = await desktop.applyUpdate()
      if (!started) setRestarting('failed')
      return
    }
    try {
      const result = await applyPreparedUpdate(client)
      if (!result.scheduled) setRestarting('failed')
    } catch {
      setRestarting('failed')
    }
  }

  // Server admin notification banner (immutable container or systemd VPS)
  if (canShowServerNotice) {
    const latest = serverInstall?.latest_release
    if (!serverInstall?.update_available || !latest || dismissedServer === latest.version) {
      return null
    }
    return (
      <Banner
        eyebrow={t('settings.privacyServer.installationTitle')}
        title={t('common.updateBanner.available', { version: latest.version })}
        hint={t('common.updateBanner.serverHint')}
        action={
          <div className="update-banner__actions">
            <a
              className="button button--primary"
              href={latest.url}
              target="_blank"
              rel="noopener noreferrer"
            >
              {t('common.updateBanner.viewRelease')}
            </a>
            <button
              className="button button--quiet"
              type="button"
              aria-label={t('common.updateBanner.dismiss')}
              onClick={() => {
                writeStorage(DISMISSED_SERVER_KEY, latest.version)
                setDismissedServer(latest.version)
              }}
            >
              {t('common.actions.close')}
            </button>
          </div>
        }
      />
    )
  }

  const state = status?.state ?? 'idle'
  const version = status?.version ?? announced?.latestVersion ?? ''
  const notice = attemptNotice(status, dismissed)

  function dismissRelease(targetVersion: string): void {
    const clean = targetVersion.trim()
    if (!clean) return
    writeStorage(DISMISSED_RELEASE_KEY, clean)
    setDismissedRelease(clean)
  }

  async function handleStartDownload(): Promise<void> {
    setDismissedFailure(false)
    await start()
  }

  if (restarting === 'restarting') {
    return (
      <Banner
        eyebrow={t('settings.privacyServer.installationTitle')}
        title={t('common.updateBanner.ready', { version })}
        hint={desktop ? t('common.status.loading') : t('common.updateBanner.restartingWeb')}
      />
    )
  }
  if (state === 'ready' && version && version !== status?.current_version) {
    if (dismissedRelease === version) return null
    const failedAttempt = status?.last_attempt?.status === 'failed' && status.last_attempt.version === version
      ? status.last_attempt
      : null
    if (failedAttempt) {
      return (
        <Banner
          eyebrow={t('common.status.warning')}
          title={t('common.updateBanner.ready', { version })}
          hint={restarting === 'failed' ? t('common.errors.generic') : (failedAttempt.message ?? t('common.errors.tryAgain'))}
          notes={status?.notes ?? null}
          dismissLabel={t('common.updateBanner.dismiss')}
          onDismiss={() => dismissRelease(version)}
          action={
            <button className="button button--primary" type="button" onClick={() => void restart()}>
              {t('common.actions.retry')}
            </button>
          }
        />
      )
    }
    return (
      <Banner
        eyebrow={t('common.status.ready')}
        title={t('common.updateBanner.ready', { version })}
        hint={restarting === 'failed' ? t('common.errors.generic') : t('settings.privacyServer.versionLabel', { version })}
        notes={status?.notes ?? null}
        dismissLabel={t('common.updateBanner.dismiss')}
        onDismiss={() => dismissRelease(version)}
        action={
          <button className="button button--primary" type="button" onClick={() => void restart()}>
            {t('common.updateBanner.restartNow')}
          </button>
        }
      />
    )
  }
  if (state === 'checking' || state === 'downloading' || state === 'verifying' || state === 'extracting' || state === 'validating') {
    const percent = status?.progress != null ? Math.round(status.progress * 100) : null
    const bytes = status?.bytes_total ? ` · ${formatMegabytes(status.bytes_done)} / ${formatMegabytes(status.bytes_total)}` : ''
    const downloadLabel = t('common.updateBanner.downloading', { version })
    return (
      <Banner
        eyebrow={downloadLabel}
        title={`${status?.label ?? downloadLabel}${percent !== null ? ` — ${percent}%` : ''}`}
        hint={`${t('settings.privacyServer.versionLabel', { version: version || status?.current_version || '' })}${bytes}`}
        progress={percent}
        progressLabel={downloadLabel}
      />
    )
  }
  if (state === 'failed') {
    if (dismissedFailure) return null
    return (
      <Banner
        eyebrow={t('common.status.error')}
        title={status?.error?.message ?? t('common.errors.generic')}
        hint={status?.error?.hint ?? t('common.errors.tryAgain')}
        dismissLabel={t('common.updateBanner.dismiss')}
        onDismiss={() => setDismissedFailure(true)}
        action={
          <button className="button button--primary" type="button" onClick={() => void handleStartDownload()}>
            {t('common.actions.retry')}
          </button>
        }
      />
    )
  }
  if (notice) {
    const { attempt } = notice
    if (attempt.status === 'failed') {
      return (
        <Banner
          eyebrow={t('common.status.warning')}
          title={t('settings.privacyServer.versionLabel', { version: attempt.version })}
          hint={attempt.message ?? t('common.errors.generic')}
          action={
            <button
              className="button button--quiet"
              type="button"
              aria-label={t('common.updateBanner.dismiss')}
              onClick={() => { writeStorage(DISMISSED_KEY, notice.key); setDismissed(notice.key) }}
            >
              {t('common.actions.close')}
            </button>
          }
        />
      )
    }
    const rolledBack = attempt.status === 'rolled_back'
    return (
      <Banner
        eyebrow={rolledBack ? t('common.status.warning') : t('common.status.ready')}
        title={t('settings.privacyServer.versionLabel', {
          version: rolledBack ? (attempt.restored ?? status?.current_version ?? attempt.version) : attempt.version,
        })}
        hint={rolledBack ? (attempt.message ?? t('common.errors.generic')) : t('settings.privacyServer.installationTitle')}
        action={
          <button
            className="button button--quiet"
            type="button"
            aria-label={t('common.updateBanner.dismiss')}
            onClick={() => { writeStorage(DISMISSED_KEY, notice.key); setDismissed(notice.key) }}
          >
            {rolledBack ? t('common.actions.close') : t('common.actions.done')}
          </button>
        }
      />
    )
  }
  if (announced && announced.latestVersion !== status?.current_version && (state === 'idle' || state === 'up_to_date')) {
    if (dismissedRelease === announced.latestVersion) return null
    return (
      <Banner
        eyebrow={t('settings.privacyServer.installationTitle')}
        title={t('common.updateBanner.available', { version: announced.latestVersion })}
        hint={requestFailed ? t('common.errors.generic') : t('settings.privacyServer.versionLabel', { version: announced.currentVersion })}
        dismissLabel={t('common.updateBanner.dismiss')}
        onDismiss={() => dismissRelease(announced.latestVersion)}
        action={
          <button className="button button--primary" type="button" onClick={() => void handleStartDownload()}>
            {t('common.updateBanner.downloadNow')}
          </button>
        }
      />
    )
  }
  return null
}

function Banner({ eyebrow, title, hint, notes, progress, progressLabel, action, onDismiss, dismissLabel }: {
  eyebrow: string
  title: string
  hint: string
  notes?: string | null
  progress?: number | null
  progressLabel?: string
  action?: ReactNode
  onDismiss?: () => void
  dismissLabel?: string
}) {
  return (
    <aside className="update-banner" role="status" aria-label={eyebrow} data-testid="update-banner">
      <div className="update-banner__copy">
        <span className="update-banner__eyebrow">{eyebrow}</span>
        <strong>{title}</strong>
        {progress !== undefined && (
          <progress
            className="update-banner__progress orin-progress"
            max={100}
            value={progress ?? undefined}
            aria-label={progressLabel ?? eyebrow}
          />
        )}
        <span className="update-banner__hint">{hint}</span>
        {notes && <span className="update-banner__notes">{notes}</span>}
      </div>
      {(action || onDismiss) && (
        <div className="update-banner__controls">
          {action}
          {onDismiss && (
            <button
              type="button"
              className="update-banner__close"
              data-testid="update-banner-close"
              aria-label={dismissLabel ?? 'Fechar'}
              title={dismissLabel ?? 'Fechar'}
              onClick={onDismiss}
            >
              ×
            </button>
          )}
        </div>
      )}
    </aside>
  )
}
