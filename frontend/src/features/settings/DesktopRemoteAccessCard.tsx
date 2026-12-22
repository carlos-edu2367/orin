import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import type { DeviceItem, PairingCode } from '../../api/devices'
import { ApiError } from '../../api/errors'
import {
  createRemotePairingCode,
  getRemoteAccessStatus,
  listRemoteDevices,
  revokeRemoteDevice,
  setRemoteAccessPassword,
  startRemoteAccess,
  stopRemoteAccess,
  type RemoteAccessMode,
  type RemoteAccessStatus,
} from '../../api/remoteAccess'
import { QrCodeSvg } from '../../components/QrCodeSvg'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import { useI18n } from '../../i18n'
import { copyTextToClipboard } from '../../utils/clipboard'

const POLL_INTERVAL_MS = 1000
const MIN_PASSWORD_LEN = 10

function computeRemainingSeconds(expiresAt: string, nowMs: number): number {
  const target = Date.parse(expiresAt)
  if (!Number.isFinite(target)) return 0
  return Math.max(0, Math.ceil((target - nowMs) / 1000))
}

function formatCountdown(seconds: number): string {
  const mins = Math.floor(seconds / 60)
  const secs = seconds % 60
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
}

function pairingMatchesServerUrl(qrPayload: string, activeUrl: string): boolean {
  const normalizedActive = activeUrl.trim().replace(/\/+$/, '')
  if (!normalizedActive) return false
  if (qrPayload.includes(normalizedActive)) return true
  try {
    const parsed = new URL(qrPayload)
    const serverParam = (parsed.searchParams.get('server') ?? '').trim().replace(/\/+$/, '')
    return serverParam === normalizedActive
  } catch {
    return false
  }
}

function extractErrorMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError && err.serverMessage) {
    return err.serverMessage
  }
  if (err instanceof Error && err.message) {
    return err.message
  }
  return fallback
}

export function DesktopRemoteAccessCard({ client: providedClient }: { client?: ApiClient }) {
  const protectedForm = useProtectedSurface()
  const client = useMemo(() => providedClient ?? createBrowserApiClient(), [providedClient])
  const { t, locale } = useI18n()

  const [status, setStatus] = useState<RemoteAccessStatus | null>(null)
  const [devices, setDevices] = useState<DeviceItem[]>([])
  const [pairing, setPairing] = useState<PairingCode | null>(null)
  const [nowMs, setNowMs] = useState(() => Date.now())

  const [selectedMode, setSelectedMode] = useState<RemoteAccessMode>('cloudflare')
  const [customUrl, setCustomUrl] = useState('')
  const [lanPort, setLanPort] = useState('49210')
  const [setupPassword, setSetupPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [advancedOpen, setAdvancedOpen] = useState(false)

  const [busy, setBusy] = useState(false)
  const [qrBusy, setQrBusy] = useState(false)
  const [passwordBusy, setPasswordBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const applyStatus = useCallback((next: RemoteAccessStatus, syncDrafts = false) => {
    setStatus(next)
    if (syncDrafts) {
      setSelectedMode(next.mode)
      setCustomUrl(next.custom_url ?? '')
      setLanPort(String(next.lan_port))
    }
  }, [])

  // Initial load of status + paired devices
  useEffect(() => {
    const controller = new AbortController()
    void Promise.allSettled([
      getRemoteAccessStatus(client, controller.signal),
      listRemoteDevices(client, controller.signal),
    ]).then(([statusRes, devicesRes]) => {
      if (controller.signal.aborted) return
      if (statusRes.status === 'fulfilled') {
        applyStatus(statusRes.value, true)
      }
      if (devicesRes.status === 'fulfilled') {
        setDevices(devicesRes.value)
      }
    })
    return () => controller.abort()
  }, [client, applyStatus])

  // Poll while Cloudflare binary is downloading or tunnel is starting
  const transitioning = status?.state === 'downloading' || status?.state === 'starting'
  useEffect(() => {
    if (!transitioning) return undefined
    const timer = window.setInterval(() => {
      void getRemoteAccessStatus(client)
        .then((next) => {
          applyStatus(next, false)
          if (next.state === 'error' && next.error) {
            setError(next.error)
          }
        })
        .catch(() => undefined)
    }, POLL_INTERVAL_MS)
    return () => window.clearInterval(timer)
  }, [client, transitioning, applyStatus])

  // Automatically generate a ready-to-scan QR code as soon as the tunnel transitions to running
  const activeUrl = status?.running ? status.public_url : null
  const activePairing =
    activeUrl && pairing && pairingMatchesServerUrl(pairing.qrPayload, activeUrl) ? pairing : null

  useEffect(() => {
    if (!activeUrl || activePairing) return undefined
    let cancelled = false
    void createRemotePairingCode(client)
      .then((issued) => {
        if (!cancelled) {
          setPairing(issued)
          setNowMs(Date.now())
        }
      })
      .catch(() => undefined)
    return () => {
      cancelled = true
    }
  }, [activeUrl, activePairing, client])

  // Countdown tick for ephemeral QR code
  useEffect(() => {
    if (!activePairing) return undefined
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [activePairing])

  const pairingRemaining = activePairing ? computeRemainingSeconds(activePairing.expiresAt, nowMs) : 0
  const pairingExpired = Boolean(activePairing) && pairingRemaining <= 0

  const statusBadge = useMemo(() => {
    const state = status?.state ?? 'stopped'
    if (state === 'downloading') return { label: t('settings.remoteAccess.badgeDownloading'), tone: 'is-pending' }
    if (state === 'starting') return { label: t('settings.remoteAccess.badgeStarting'), tone: 'is-pending' }
    if (state === 'running') {
      if (status?.mode === 'lan') return { label: t('settings.remoteAccess.badgeRunningLan'), tone: 'is-active' }
      if (status?.mode === 'custom') return { label: t('settings.remoteAccess.badgeRunningCustom'), tone: 'is-active' }
      return { label: t('settings.remoteAccess.badgeRunningCloudflare'), tone: 'is-active' }
    }
    if (state === 'error') return { label: t('settings.remoteAccess.badgeError'), tone: 'is-danger' }
    return { label: t('settings.remoteAccess.badgeStopped'), tone: '' }
  }, [status?.state, status?.mode, t])

  const primaryActivateLabel = useMemo(() => {
    if (selectedMode === 'lan') return t('settings.remoteAccess.activateLan')
    if (selectedMode === 'custom') return t('settings.remoteAccess.activateCustom')
    return t('settings.remoteAccess.activateOneClick')
  }, [selectedMode, t])

  async function handleStart(event?: FormEvent) {
    event?.preventDefault()
    setError(null)
    setNotice(null)

    const needsPassword = !status?.password_configured
    if (needsPassword && setupPassword.length < MIN_PASSWORD_LEN) {
      setError(t('settings.remoteAccess.passwordTooShort'))
      return
    }

    const parsedPort = Number.parseInt(lanPort, 10)
    setBusy(true)
    try {
      const next = await startRemoteAccess(client, {
        mode: selectedMode,
        custom_url: selectedMode === 'custom' ? customUrl.trim() : undefined,
        lan_port: Number.isFinite(parsedPort) ? parsedPort : undefined,
        password: needsPassword ? setupPassword : undefined,
      })
      applyStatus(next, false)
      setSetupPassword('')
    } catch (err) {
      setError(extractErrorMessage(err, t('settings.remoteAccess.genericError')))
    } finally {
      setBusy(false)
    }
  }

  async function handleStop() {
    setError(null)
    setNotice(null)
    setBusy(true)
    try {
      const next = await stopRemoteAccess(client)
      applyStatus(next, false)
      setPairing(null)
    } catch (err) {
      setError(extractErrorMessage(err, t('settings.remoteAccess.genericError')))
    } finally {
      setBusy(false)
    }
  }

  async function handleRegenerateQr() {
    setError(null)
    setQrBusy(true)
    try {
      const issued = await createRemotePairingCode(client)
      setPairing(issued)
      setNowMs(Date.now())
    } catch (err) {
      setError(extractErrorMessage(err, t('settings.remoteAccess.genericError')))
    } finally {
      setQrBusy(false)
    }
  }

  async function handleSaveNewPassword(event: FormEvent) {
    event.preventDefault()
    setError(null)
    setNotice(null)
    if (newPassword.length < MIN_PASSWORD_LEN) {
      setError(t('settings.remoteAccess.passwordTooShort'))
      return
    }
    setPasswordBusy(true)
    try {
      const next = await setRemoteAccessPassword(client, { password: newPassword })
      applyStatus(next, false)
      setNewPassword('')
      setNotice(t('settings.remoteAccess.passwordSaved'))
    } catch (err) {
      setError(extractErrorMessage(err, t('settings.remoteAccess.genericError')))
    } finally {
      setPasswordBusy(false)
    }
  }

  async function handleRevoke(deviceId: string) {
    setError(null)
    try {
      await revokeRemoteDevice(client, deviceId)
      setDevices((prev) => prev.filter((item) => item.deviceId !== deviceId))
    } catch (err) {
      setError(extractErrorMessage(err, t('settings.remoteAccess.genericError')))
    }
  }

  async function handleCopyUrl(value: string, customNotice?: string) {
    const ok = await copyTextToClipboard(value)
    if (ok) {
      setNotice(customNotice ?? t('settings.remoteAccess.copiedUrl'))
    }
  }

  function formatDate(iso: string | null): string {
    if (!iso) return ''
    const parsed = new Date(iso)
    if (Number.isNaN(parsed.getTime())) return iso
    return parsed.toLocaleString(locale === 'pt-BR' ? 'pt-BR' : 'en-US', {
      dateStyle: 'short',
      timeStyle: 'short',
    })
  }

  const downloadPercent =
    status?.download_progress != null ? Math.round(status.download_progress * 100) : null

  return (
    <section
      className="devices-access__card orin-glass-card remote-access-card"
      data-testid="desktop-remote-access-card"
      aria-labelledby="desktop-remote-access-heading"
    >
      <div className="remote-access-card__header">
        <div className="remote-access-card__title-group">
          <h2 id="desktop-remote-access-heading">{t('settings.remoteAccess.title')}</h2>
          <p className="devices-access__hint">{t('settings.remoteAccess.description')}</p>
        </div>
        <span
          className={`devices-access__push-badge ${statusBadge.tone}`.trim()}
          data-testid="remote-access-status-badge"
        >
          {statusBadge.label}
        </span>
      </div>

      {error && (
        <p className="remote-access-card__alert" role="alert" data-testid="remote-access-error">
          {error}
        </p>
      )}
      {notice && (
        <p className="remote-access-card__notice" role="status" data-testid="remote-access-notice">
          {notice}
        </p>
      )}

      {transitioning && (
        <div className="remote-access-card__progress" role="status" data-testid="remote-access-progress">
          <p className="remote-access-card__progress-label">
            {status?.state === 'downloading'
              ? `${t('settings.remoteAccess.downloadingProgress')}${downloadPercent !== null ? ` (${downloadPercent}%)` : ''}`
              : t('settings.remoteAccess.startingTunnel')}
          </p>
          <progress
            className="orin-progress"
            max={100}
            value={status?.state === 'downloading' ? (downloadPercent ?? undefined) : undefined}
            aria-label={t('settings.remoteAccess.downloadingProgress')}
          />
          <div className="devices-access__actions">
            <button
              type="button"
              className="button button--quiet"
              onClick={() => void handleStop()}
              disabled={busy}
            >
              {t('common.actions.cancel')}
            </button>
          </div>
        </div>
      )}

      {!transitioning && !status?.running && (
        <form className="remote-access-card__setup" onSubmit={(event) => void handleStart(event)} {...protectedForm}>
          {!status?.password_configured && (
            <div className="remote-access-card__field">
              <label htmlFor="remote-access-initial-password">
                {t('settings.remoteAccess.passwordLabel')}
              </label>
              <input
                id="remote-access-initial-password"
                type="password"
                autoComplete="new-password"
                minLength={MIN_PASSWORD_LEN}
                value={setupPassword}
                onChange={(event) => setSetupPassword(event.target.value)}
                placeholder={t('settings.remoteAccess.passwordPlaceholder')}
                data-testid="remote-access-password-input"
              />
              <span className="devices-access__hint">{t('settings.remoteAccess.passwordHint')}</span>
            </div>
          )}

          <div className="devices-access__actions">
            <button
              type="submit"
              className="button button--primary"
              disabled={busy}
              data-testid="remote-access-start-button"
            >
              {busy ? t('settings.remoteAccess.activating') : primaryActivateLabel}
            </button>
          </div>
        </form>
      )}

      {status?.running && status.public_url && (
        <div className="remote-access-card__live" data-testid="remote-access-live">
          <div className="remote-access-card__url-box">
            <div className="remote-access-card__url-copy">
              <span className="devices-access__apk-modes-label">
                {t('settings.remoteAccess.publicUrlLabel')}
              </span>
              <code className="remote-access-card__url-code" data-testid="remote-access-public-url">
                {status.public_url}
              </code>
              {status.mode === 'custom' && status.local_bind_url && (
                <span className="devices-access__hint">
                  {t('settings.remoteAccess.localBindLabel')}: <code>{status.local_bind_url}</code>
                </span>
              )}
              <span className="devices-access__hint">
                {t('settings.remoteAccess.manualLoginHint', { username: status.username })}
              </span>
            </div>
            <div className="devices-access__actions">
              <button
                type="button"
                className="button button--quiet"
                onClick={() => void handleCopyUrl(status.public_url!)}
                data-testid="remote-access-copy-url"
              >
                {t('common.actions.copy')}
              </button>
              <button
                type="button"
                className="button button--quiet"
                onClick={() => void handleStop()}
                disabled={busy}
                data-testid="remote-access-stop-button"
              >
                {busy ? t('settings.remoteAccess.deactivating') : t('settings.remoteAccess.deactivate')}
              </button>
            </div>
          </div>

          <div className="remote-access-card__pairing" {...protectedForm}>
            <div className="remote-access-card__pairing-copy">
              <h3>{t('settings.remoteAccess.qrTitle')}</h3>
              <p className="devices-access__hint">{t('settings.remoteAccess.qrSubtitle')}</p>
              {activePairing && (
                <p className="devices-access__hint" data-testid="remote-access-qr-countdown">
                  {pairingExpired
                    ? t('settings.remoteAccess.qrExpired')
                    : t('settings.remoteAccess.qrExpires', { countdown: formatCountdown(pairingRemaining) })}
                </p>
              )}
              <div className="devices-access__actions">
                <button
                  type="button"
                  className="button button--primary"
                  onClick={() => void handleRegenerateQr()}
                  disabled={qrBusy}
                  data-testid="remote-access-new-qr-button"
                >
                  {qrBusy ? t('settings.remoteAccess.generatingQr') : t('settings.remoteAccess.generateNewQr')}
                </button>
                {activePairing && !pairingExpired && (
                  <button
                    type="button"
                    className="button button--quiet"
                    onClick={() => void handleCopyUrl(activePairing.qrPayload, t('settings.remoteAccess.copiedPairingLink'))}
                    data-testid="remote-access-copy-pairing-link"
                  >
                    {t('settings.remoteAccess.copyPairingLink')}
                  </button>
                )}
              </div>
            </div>

            {activePairing && !pairingExpired && (
              <div className="remote-access-card__qr-wrap" data-testid="remote-access-pairing-qr">
                <QrCodeSvg
                  value={activePairing.qrPayload}
                  size={192}
                  label={t('settings.remoteAccess.qrTitle')}
                />
              </div>
            )}
          </div>
        </div>
      )}

      {/* Paired devices list */}
      <div className="remote-access-card__devices" data-testid="remote-access-devices">
        <h3>{t('settings.remoteAccess.devicesTitle')}</h3>
        {devices.length === 0 ? (
          <p className="devices-access__hint">{t('settings.remoteAccess.devicesEmpty')}</p>
        ) : (
          <ul className="remote-access-card__device-list">
            {devices.map((device) => (
              <li
                key={device.deviceId}
                className="remote-access-card__device-row"
                data-testid={`remote-device-${device.deviceId}`}
              >
                <div className="remote-access-card__device-meta">
                  <strong>{device.deviceName}</strong>
                  <span className="devices-access__hint">
                    {device.platform} · {formatDate(device.lastSeenAt)}
                  </span>
                </div>
                <button
                  type="button"
                  className="button button--quiet"
                  onClick={() => void handleRevoke(device.deviceId)}
                  data-testid={`remote-device-revoke-${device.deviceId}`}
                >
                  {t('settings.remoteAccess.revokeDevice')}
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      {/* Collapsible Advanced Options: LAN/Wi-Fi, Custom URL, Change Password */}
      <div className="remote-access-card__advanced">
        <button
          type="button"
          className="remote-access-card__advanced-toggle"
          aria-expanded={advancedOpen}
          onClick={() => setAdvancedOpen((prev) => !prev)}
          data-testid="remote-access-advanced-toggle"
        >
          <span>{t('settings.remoteAccess.advancedToggle')}</span>
          <span aria-hidden="true">{advancedOpen ? '−' : '+'}</span>
        </button>

        {advancedOpen && (
          <div className="remote-access-card__advanced-body" data-testid="remote-access-advanced-panel">
            <div className="remote-access-card__modes" role="radiogroup" aria-label={t('settings.remoteAccess.advancedToggle')}>
              {(
                [
                  {
                    id: 'cloudflare' as const,
                    title: t('settings.remoteAccess.modeCloudflareTitle'),
                    desc: t('settings.remoteAccess.modeCloudflareDesc'),
                  },
                  {
                    id: 'lan' as const,
                    title: t('settings.remoteAccess.modeLanTitle'),
                    desc: t('settings.remoteAccess.modeLanDesc'),
                  },
                  {
                    id: 'custom' as const,
                    title: t('settings.remoteAccess.modeCustomTitle'),
                    desc: t('settings.remoteAccess.modeCustomDesc'),
                  },
                ] as const
              ).map((option) => (
                <button
                  key={option.id}
                  type="button"
                  role="radio"
                  aria-checked={selectedMode === option.id}
                  className={`remote-access-card__mode-option${selectedMode === option.id ? ' is-selected' : ''}`}
                  onClick={() => setSelectedMode(option.id)}
                  data-testid={`remote-mode-${option.id}`}
                >
                  <strong>{option.title}</strong>
                  <span>{option.desc}</span>
                </button>
              ))}
            </div>

            {selectedMode === 'lan' && (
              <div className="remote-access-card__advanced-fields">
                <p className="devices-access__hint">
                  {status?.lan_ip
                    ? t('settings.remoteAccess.lanIpDetected', { ip: status.lan_ip })
                    : t('settings.remoteAccess.lanIpMissing')}
                </p>
                <div className="remote-access-card__field">
                  <label htmlFor="remote-access-lan-port">{t('settings.remoteAccess.lanPortLabel')}</label>
                  <input
                    id="remote-access-lan-port"
                    type="number"
                    min={1024}
                    max={65535}
                    value={lanPort}
                    onChange={(event) => setLanPort(event.target.value)}
                    data-testid="remote-access-lan-port-input"
                  />
                </div>
              </div>
            )}

            {selectedMode === 'custom' && (
              <div className="remote-access-card__advanced-fields">
                <div className="remote-access-card__field">
                  <label htmlFor="remote-access-custom-url">{t('settings.remoteAccess.customUrlLabel')}</label>
                  <input
                    id="remote-access-custom-url"
                    type="url"
                    value={customUrl}
                    onChange={(event) => setCustomUrl(event.target.value)}
                    placeholder={t('settings.remoteAccess.customUrlPlaceholder')}
                    data-testid="remote-access-custom-url-input"
                  />
                </div>
                <div className="remote-access-card__field">
                  <label htmlFor="remote-access-custom-port">{t('settings.remoteAccess.lanPortLabel')}</label>
                  <input
                    id="remote-access-custom-port"
                    type="number"
                    min={1024}
                    max={65535}
                    value={lanPort}
                    onChange={(event) => setLanPort(event.target.value)}
                  />
                </div>
              </div>
            )}

            {status?.running && selectedMode !== status.mode && (
              <div className="devices-access__actions">
                <button
                  type="button"
                  className="button button--primary"
                  onClick={() => void handleStart()}
                  disabled={busy}
                  data-testid="remote-access-apply-mode-button"
                >
                  {busy ? t('settings.remoteAccess.activating') : primaryActivateLabel}
                </button>
              </div>
            )}

            {status?.password_configured && (
              <form
                className="remote-access-card__password-change"
                onSubmit={(event) => void handleSaveNewPassword(event)}
                {...protectedForm}
              >
                <div className="remote-access-card__field">
                  <label htmlFor="remote-access-change-password">
                    {t('settings.remoteAccess.changePasswordTitle')}
                  </label>
                  <input
                    id="remote-access-change-password"
                    type="password"
                    autoComplete="new-password"
                    minLength={MIN_PASSWORD_LEN}
                    value={newPassword}
                    onChange={(event) => setNewPassword(event.target.value)}
                    placeholder={t('settings.remoteAccess.passwordPlaceholder')}
                    data-testid="remote-access-new-password-input"
                  />
                </div>
                <button
                  type="submit"
                  className="button button--quiet"
                  disabled={passwordBusy}
                  data-testid="remote-access-save-password-button"
                >
                  {passwordBusy ? t('settings.remoteAccess.savingPassword') : t('settings.remoteAccess.savePassword')}
                </button>
              </form>
            )}
          </div>
        )}
      </div>
    </section>
  )
}
