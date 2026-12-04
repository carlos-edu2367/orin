import { useEffect, useState, type ReactNode } from 'react'
import { createBrowserApiClient } from '../api/client'
import type { UpdateAttempt, UpdateJobStatus } from '../api/updateJob'
import { formatMegabytes, useUpdateJob } from '../features/updates/useUpdateJob'
import { useI18n } from '../i18n'

export type DesktopUpdate = {
  currentVersion: string
  latestVersion: string
}

const DISMISSED_KEY = 'orin.update.dismissed-attempt'

function readDismissed(): string | null {
  try { return window.localStorage.getItem(DISMISSED_KEY) } catch { return null }
}
function rememberDismissed(value: string): void {
  try { window.localStorage.setItem(DISMISSED_KEY, value) } catch { /* a private window just shows it again */ }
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

/**
 * The desktop update flow: learn that a release exists, download it in the
 * background (Orin keeps working), then offer one button to restart onto it.
 * Everything risky (verification, the switch, the automatic rollback) happens
 * in the backend and the CLI; this only reports it.
 */
export function UpdateBanner() {
  const { t } = useI18n()
  const desktop = typeof window !== 'undefined' ? window.orinDesktop : undefined
  const [client] = useState(() => createBrowserApiClient())
  const [announced, setAnnounced] = useState<{ currentVersion: string; latestVersion: string } | null>(null)
  const [restarting, setRestarting] = useState<'idle' | 'restarting' | 'failed'>('idle')
  const [dismissed, setDismissed] = useState<string | null>(readDismissed)
  const { status, start, requestFailed } = useUpdateJob(client, desktop !== undefined)

  useEffect(() => {
    if (!desktop) return undefined
    return desktop.onUpdateAvailable((candidate) => {
      if (!candidate || typeof candidate.currentVersion !== 'string' || typeof candidate.latestVersion !== 'string') return
      setAnnounced(candidate)
    })
  }, [desktop])

  if (!desktop) return null

  async function restart() {
    if (restarting === 'restarting') return
    setRestarting('restarting')
    const started = await window.orinDesktop?.applyUpdate?.()
    if (!started) setRestarting('failed')
  }

  const state = status?.state ?? 'idle'
  const version = status?.version ?? announced?.latestVersion ?? ''
  const notice = attemptNotice(status, dismissed)

  if (restarting === 'restarting') {
    return (
      <Banner
        eyebrow={t('settings.privacyServer.installationTitle')}
        title={t('common.updateBanner.ready', { version })}
        hint={t('common.status.loading')}
      />
    )
  }
  if (state === 'ready' && version && version !== status?.current_version) {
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
    return (
      <Banner
        eyebrow={t('common.status.error')}
        title={status?.error?.message ?? t('common.errors.generic')}
        hint={status?.error?.hint ?? t('common.errors.tryAgain')}
        action={
          <button className="button button--primary" type="button" onClick={() => void start()}>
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
              onClick={() => { rememberDismissed(notice.key); setDismissed(notice.key) }}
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
            onClick={() => { rememberDismissed(notice.key); setDismissed(notice.key) }}
          >
            {rolledBack ? t('common.actions.close') : t('common.actions.done')}
          </button>
        }
      />
    )
  }
  if (announced && announced.latestVersion !== status?.current_version && (state === 'idle' || state === 'up_to_date')) {
    return (
      <Banner
        eyebrow={t('settings.privacyServer.installationTitle')}
        title={t('common.updateBanner.available', { version: announced.latestVersion })}
        hint={requestFailed ? t('common.errors.generic') : t('settings.privacyServer.versionLabel', { version: announced.currentVersion })}
        action={
          <button className="button button--primary" type="button" onClick={() => void start()}>
            {t('common.actions.continue')}
          </button>
        }
      />
    )
  }
  return null
}

function Banner({ eyebrow, title, hint, notes, progress, progressLabel, action }: {
  eyebrow: string
  title: string
  hint: string
  notes?: string | null
  progress?: number | null
  progressLabel?: string
  action?: ReactNode
}) {
  return (
    <aside className="update-banner" role="status" aria-label={eyebrow}>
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
      {action}
    </aside>
  )
}
