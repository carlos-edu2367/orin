import { useEffect, useMemo, useState, type FormEvent } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import {
  createPairingCode,
  createPat,
  listDevices,
  listPats,
  revokeDevice,
  revokePat,
  type CreatedPat,
  type DeviceItem,
  type DevicePushMode,
  type DevicePushUrgencyPolicy,
  type PairingCode,
  type PatItem,
} from '../../api/devices'
import {
  getMobileCompatibility,
  testMobilePush,
  type MobileCompatibilityInfo,
} from '../../api/mobilePush'
import { useSession } from '../../app/useSession'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import { QrCodeSvg } from '../../components/QrCodeSvg'
import { useI18n, type TranslateFn, type TranslationKey } from '../../i18n'
import { copyTextToClipboard } from '../../utils/clipboard'
import { authMessage } from '../auth/authErrors'
import { SettingsSection } from './SettingsSection'

const SCOPE_META: ReadonlyArray<{
  scope: string
  label: string
  descriptionKey: TranslationKey
  adminOnly?: boolean
}> = [
  { scope: 'pulse:read', label: 'pulse:read', descriptionKey: 'settings.devicesAccess.scopePulseRead' },
  {
    scope: 'pulse:interact',
    label: 'pulse:interact',
    descriptionKey: 'settings.devicesAccess.scopePulseInteract',
  },
  {
    scope: 'pulse:approve',
    label: 'pulse:approve',
    descriptionKey: 'settings.devicesAccess.scopePulseApprove',
  },
  { scope: 'code:full', label: 'code:full', descriptionKey: 'settings.devicesAccess.scopeCodeFull' },
  {
    scope: 'admin',
    label: 'admin',
    descriptionKey: 'settings.devicesAccess.scopeAdmin',
    adminOnly: true,
  },
]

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

function formatIsoShort(value: string | null, locale: string, neverLabel: string): string {
  if (!value) return neverLabel
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  const intlLocale = locale === 'pt-BR' ? 'pt-BR' : 'en-US'
  return date.toLocaleString(intlLocale, { dateStyle: 'short', timeStyle: 'short' })
}

export function formatPushModeLabel(mode: DevicePushMode | string, t: TranslateFn): string {
  if (mode === 'relay') return t('settings.devicesAccess.pushModeRelay')
  if (mode === 'direct_sse') return t('settings.devicesAccess.pushModeDirectSse')
  if (mode === 'unified_push') return t('settings.devicesAccess.pushModeUnifiedPush')
  return t('settings.devicesAccess.pushModeDisabled')
}

function formatUrgencyPolicyLabel(policy: DevicePushUrgencyPolicy | string, t: TranslateFn): string {
  if (policy === 'approvals_only') return t('settings.devicesAccess.urgencyApprovalsOnly')
  if (policy === 'urgent_only') return t('settings.devicesAccess.urgencyUrgentOnly')
  if (policy === 'muted') return t('settings.devicesAccess.urgencyMuted')
  return t('settings.devicesAccess.urgencyAll')
}

export function MobileApkCompatibilityCard({ client }: { client: ApiClient }) {
  const { t } = useI18n()
  const [compat, setCompat] = useState<MobileCompatibilityInfo | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    void getMobileCompatibility(client, controller.signal)
      .then((info) => {
        if (!controller.signal.aborted) {
          setCompat(info)
        }
      })
      .catch(() => {
        // Silently ignore when unavailable in local or minimal mock setups
      })
    return () => controller.abort()
  }, [client])

  if (!compat) return null

  return (
    <section
      className="devices-access__card orin-glass-card devices-access__apk-card"
      data-testid="mobile-apk-compatibility-card"
      aria-labelledby="mobile-apk-compatibility-heading"
    >
      <div className="devices-access__apk-layout">
        <div className="devices-access__apk-copy">
          <h2 id="mobile-apk-compatibility-heading">{t('settings.devicesAccess.apkCardTitle')}</h2>
          <p className="devices-access__hint">{t('settings.devicesAccess.apkCardDescription')}</p>

          <div className="devices-access__apk-meta">
            <span className="devices-access__push-badge is-active" data-testid="mobile-apk-latest-version">
              {t('settings.devicesAccess.apkLatestVersion', { version: compat.latest_apk_version })}
            </span>
            <span className="devices-access__push-badge" data-testid="mobile-apk-min-version">
              {t('settings.devicesAccess.apkMinVersion', { version: compat.min_apk_version })}
            </span>
          </div>

          {compat.supported_push_modes.length > 0 && (
            <div className="devices-access__apk-modes">
              <span className="devices-access__apk-modes-label">
                {t('settings.devicesAccess.apkSupportedModes')}
              </span>
              <div className="devices-access__apk-modes-list">
                {compat.supported_push_modes.map((mode) => (
                  <span
                    key={mode}
                    className={`devices-access__push-badge is-${mode}`}
                    data-testid={`mobile-supported-mode-${mode}`}
                  >
                    {formatPushModeLabel(mode, t)}
                  </span>
                ))}
              </div>
            </div>
          )}

          {compat.apk_download_url ? (
            <div className="devices-access__actions">
              <a
                href={compat.apk_download_url}
                target="_blank"
                rel="noopener noreferrer"
                className="button button--primary"
                data-testid="mobile-apk-download-link"
              >
                {t('settings.devicesAccess.apkDownloadButton')}
              </a>
              {compat.releases_page_url && (
                <a
                  href={compat.releases_page_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="button button--quiet"
                  data-testid="mobile-apk-releases-link"
                >
                  {t('settings.devicesAccess.apkReleasesLink')}
                </a>
              )}
            </div>
          ) : (
            <p className="devices-access__hint">{t('settings.devicesAccess.apkDownloadUnavailable')}</p>
          )}

          {compat.sha256 && (
            <p className="devices-access__hint">
              {`${t('settings.devicesAccess.apkSha256Label')}: `}
              <code>{compat.sha256}</code>
            </p>
          )}
        </div>

        {compat.apk_download_url && (
          <div className="devices-access__apk-qr" data-testid="mobile-apk-download-qr">
            <QrCodeSvg
              value={compat.apk_download_url}
              size={136}
              label={t('settings.devicesAccess.apkDownloadQrLabel')}
            />
            <span className="devices-access__apk-qr-caption">
              {t('settings.devicesAccess.apkDownloadQrCaption')}
            </span>
          </div>
        )}
      </div>
    </section>
  )
}

export function DevicesAndKeysSection({
  client: providedClient,
  showCompatibilityCard = true,
}: {
  client?: ApiClient
  showCompatibilityCard?: boolean
}) {
  const client = useMemo(() => providedClient ?? createBrowserApiClient(), [providedClient])
  const session = useSession()
  const protectedSecret = useProtectedSurface()
  const { t, locale } = useI18n()

  const [pairing, setPairing] = useState<PairingCode | null>(null)
  const [nowMs, setNowMs] = useState(() => Date.now())
  const [devices, setDevices] = useState<DeviceItem[]>([])
  const [pats, setPats] = useState<PatItem[]>([])
  const [revealedPat, setRevealedPat] = useState<CreatedPat | null>(null)

  const [patName, setPatName] = useState('')
  const [selectedScopes, setSelectedScopes] = useState<string[]>(['pulse:read', 'pulse:interact'])
  const [expiresInDays, setExpiresInDays] = useState('')

  const [busy, setBusy] = useState(false)
  const [testingDeviceId, setTestingDeviceId] = useState<string | null>(null)
  const [pushFeedbackByDevice, setPushFeedbackByDevice] = useState<
    Record<string, { tone: 'success' | 'warning' | 'error'; text: string }>
  >({})
  const [error, setError] = useState<string | null>(null)
  const [copiedNotice, setCopiedNotice] = useState<string | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    void Promise.allSettled([
      listDevices(client, controller.signal),
      listPats(client, controller.signal),
    ]).then(([devicesRes, patsRes]) => {
      if (controller.signal.aborted) return
      if (devicesRes.status === 'fulfilled') setDevices(devicesRes.value)
      else setError(authMessage(devicesRes.reason))
      if (patsRes.status === 'fulfilled') setPats(patsRes.value)
      else setError(authMessage(patsRes.reason))
    })
    return () => controller.abort()
  }, [client])

  useEffect(() => {
    if (!pairing) return
    const timer = window.setInterval(() => {
      setNowMs(Date.now())
    }, 1000)
    return () => window.clearInterval(timer)
  }, [pairing])

  const pairingSecondsLeft = pairing ? computeRemainingSeconds(pairing.expiresAt, nowMs) : 0
  const availableScopes = useMemo(
    () => SCOPE_META.filter((item) => !item.adminOnly || session.isAdmin),
    [session.isAdmin],
  )

  async function copyText(text: string, label: string) {
    const ok = await copyTextToClipboard(text)
    if (ok) {
      setCopiedNotice(t('settings.devicesAccess.copiedNotice', { label }))
    } else {
      setCopiedNotice(null)
    }
  }

  async function handleGenerateQr() {
    setBusy(true)
    setError(null)
    setCopiedNotice(null)
    try {
      const issued = await createPairingCode(client)
      setPairing(issued)
      setNowMs(Date.now())
    } catch (failure) {
      setError(authMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  async function handleRevokeDevice(deviceId: string) {
    setBusy(true)
    setError(null)
    try {
      await revokeDevice(client, deviceId)
      setDevices((current) => current.filter((item) => item.deviceId !== deviceId))
    } catch (failure) {
      setError(authMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  async function handleTestPush(device: DeviceItem) {
    setTestingDeviceId(device.deviceId)
    setPushFeedbackByDevice((prev) => {
      const next = { ...prev }
      delete next[device.deviceId]
      return next
    })
    try {
      const res = await testMobilePush(client, {
        device_id: device.deviceId,
        urgency: 'immediate',
      })
      const modeLabel = formatPushModeLabel(res.mode, t)
      if (res.status === 'sent' || res.status === 'delivered') {
        setPushFeedbackByDevice((prev) => ({
          ...prev,
          [device.deviceId]: {
            tone: 'success',
            text: t('settings.devicesAccess.testPushSent', { mode: modeLabel }),
          },
        }))
      } else if (
        res.status === 'queued_sse' ||
        res.status === 'direct_sse' ||
        res.status === 'queued'
      ) {
        setPushFeedbackByDevice((prev) => ({
          ...prev,
          [device.deviceId]: {
            tone: 'success',
            text: t('settings.devicesAccess.testPushQueued', { mode: modeLabel }),
          },
        }))
      } else if (res.status === 'unconfigured') {
        setPushFeedbackByDevice((prev) => ({
          ...prev,
          [device.deviceId]: {
            tone: 'warning',
            text: t('settings.devicesAccess.testPushUnconfigured'),
          },
        }))
      } else if (res.status === 'failed' || res.error) {
        setPushFeedbackByDevice((prev) => ({
          ...prev,
          [device.deviceId]: {
            tone: 'error',
            text: res.error
              ? t('settings.devicesAccess.testPushFailed', { reason: res.error })
              : t('settings.devicesAccess.testPushGenericError'),
          },
        }))
      } else {
        setPushFeedbackByDevice((prev) => ({
          ...prev,
          [device.deviceId]: {
            tone: 'warning',
            text: t('settings.devicesAccess.testPushSkipped', { status: res.status }),
          },
        }))
      }
    } catch (failure) {
      setPushFeedbackByDevice((prev) => ({
        ...prev,
        [device.deviceId]: {
          tone: 'error',
          text: t('settings.devicesAccess.testPushFailed', { reason: authMessage(failure) }),
        },
      }))
    } finally {
      setTestingDeviceId(null)
    }
  }

  function toggleScope(scope: string) {
    setSelectedScopes((current) =>
      current.includes(scope) ? current.filter((item) => item !== scope) : [...current, scope],
    )
  }

  async function handleCreatePat(event: FormEvent) {
    event.preventDefault()
    if (!patName.trim()) {
      setError(t('settings.devicesAccess.errorPatNameRequired'))
      return
    }
    if (selectedScopes.length === 0) {
      setError(t('settings.devicesAccess.errorPatScopeRequired'))
      return
    }
    const parsedDays = expiresInDays.trim() ? Number.parseInt(expiresInDays.trim(), 10) : null
    if (
      parsedDays !== null &&
      (!Number.isInteger(parsedDays) || parsedDays < 1 || parsedDays > 3650)
    ) {
      setError(t('settings.devicesAccess.errorPatExpiryInvalid'))
      return
    }
    setBusy(true)
    setError(null)
    setCopiedNotice(null)
    try {
      const created = await createPat(client, {
        name: patName.trim(),
        scopes: selectedScopes,
        expiresInDays: parsedDays,
      })
      setRevealedPat(created)
      setPatName('')
      setExpiresInDays('')
      setPats(await listPats(client))
    } catch (failure) {
      setError(authMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  async function handleRevokePat(credentialRef: string) {
    setBusy(true)
    setError(null)
    try {
      await revokePat(client, credentialRef)
      setPats((current) => current.filter((item) => item.credentialRef !== credentialRef))
    } catch (failure) {
      setError(authMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  const neverLabel = t('settings.devicesAccess.never')

  return (
    <SettingsSection eyebrow={t('settings.devicesAccess.eyebrow')}>
      {error && (
        <p className="users-error" role="alert">
          {error}
        </p>
      )}
      {copiedNotice && (
        <p className="devices-access__notice" role="status">
          {copiedNotice}
        </p>
      )}

      {showCompatibilityCard && <MobileApkCompatibilityCard client={client} />}

      <section className="devices-access__card" aria-labelledby="pair-mobile-heading">
        <div className="devices-access__card-header">
          <div>
            <h2 id="pair-mobile-heading">{t('settings.devicesAccess.pairHeading')}</h2>
            <p className="devices-access__hint">{t('settings.devicesAccess.pairHint')}</p>
          </div>
          <button
            type="button"
            className="button button--primary"
            disabled={busy}
            onClick={() => void handleGenerateQr()}
          >
            {pairing
              ? t('settings.devicesAccess.generateNewQr')
              : t('settings.devicesAccess.generateQr')}
          </button>
        </div>

        {pairing && (
          <div className="devices-access__pairing" data-testid="pairing-qr-panel" {...protectedSecret}>
            <QrCodeSvg
              value={pairing.qrPayload}
              size={184}
              label={t('settings.devicesAccess.qrAriaLabel')}
            />
            <div className="devices-access__pairing-meta">
              <p className="devices-access__countdown" data-testid="pairing-countdown">
                {pairingSecondsLeft > 0
                  ? t('settings.devicesAccess.countdownActive', {
                      formatted: formatCountdown(pairingSecondsLeft),
                      seconds: pairingSecondsLeft,
                    })
                  : t('settings.devicesAccess.countdownExpired')}
              </p>
              <p className="devices-access__hint">
                {`${t('settings.devicesAccess.scopesLabel')}: `}
                <code>{pairing.scopes.join(', ')}</code>
              </p>
              <code className="qr-code__payload">{pairing.qrPayload}</code>
              <div className="devices-access__actions">
                <button
                  type="button"
                  className="button button--secondary"
                  onClick={() =>
                    void copyText(pairing.qrPayload, t('settings.devicesAccess.payloadLabel'))
                  }
                >
                  {t('settings.devicesAccess.copyPayload')}
                </button>
                <button
                  type="button"
                  className="button button--quiet"
                  onClick={() =>
                    void copyText(pairing.pairingCode, t('settings.devicesAccess.pairingCodeLabel'))
                  }
                >
                  {t('settings.devicesAccess.copyCode')}
                </button>
              </div>
            </div>
          </div>
        )}
      </section>

      <section className="devices-access__card" aria-labelledby="connected-devices-heading">
        <h2 id="connected-devices-heading">{t('settings.devicesAccess.connectedHeading')}</h2>
        {devices.length === 0 ? (
          <p className="devices-access__hint">{t('settings.devicesAccess.connectedEmpty')}</p>
        ) : (
          <table className="users-table">
            <thead>
              <tr>
                <th scope="col">{t('settings.devicesAccess.colDevice')}</th>
                <th scope="col">{t('settings.devicesAccess.colPlatform')}</th>
                <th scope="col">{t('settings.devicesAccess.colPushMode')}</th>
                <th scope="col">{t('settings.devicesAccess.colLastSeen')}</th>
                <th scope="col">{t('settings.devicesAccess.colScopes')}</th>
                <th scope="col">
                  <span className="visually-hidden">{t('settings.devicesAccess.colActions')}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {devices.map((device) => {
                const pushFeedback = pushFeedbackByDevice[device.deviceId]
                const isTesting = testingDeviceId === device.deviceId
                return (
                  <tr key={device.deviceId}>
                    <td>{device.deviceName}</td>
                    <td>
                      <code>{device.platform}</code>
                    </td>
                    <td>
                      <div className="devices-access__push-cell">
                        <span
                          className={`devices-access__push-badge is-${device.pushMode}`}
                          data-testid={`device-push-mode-${device.deviceId}`}
                        >
                          {formatPushModeLabel(device.pushMode, t)}
                        </span>
                        <span
                          className="devices-access__push-policy"
                          data-testid={`device-push-policy-${device.deviceId}`}
                        >
                          {formatUrgencyPolicyLabel(device.pushUrgencyPolicy, t)}
                        </span>
                        {pushFeedback && (
                          <span
                            className={`devices-access__push-feedback is-${pushFeedback.tone}`}
                            role={pushFeedback.tone === 'error' ? 'alert' : 'status'}
                            data-testid={`device-test-push-feedback-${device.deviceId}`}
                          >
                            {pushFeedback.text}
                          </span>
                        )}
                      </div>
                    </td>
                    <td>{formatIsoShort(device.lastSeenAt, locale, neverLabel)}</td>
                    <td>
                      <code>{device.scopes.join(', ')}</code>
                    </td>
                    <td className="users-table__actions">
                      <div className="devices-access__row-actions">
                        <button
                          type="button"
                          className="button button--secondary"
                          data-testid={`device-test-push-${device.deviceId}`}
                          disabled={busy || isTesting}
                          onClick={() => void handleTestPush(device)}
                        >
                          {isTesting
                            ? t('settings.devicesAccess.testingPush')
                            : t('settings.devicesAccess.testPush')}
                        </button>
                        <button
                          type="button"
                          className="button button--quiet button--danger"
                          disabled={busy || isTesting}
                          onClick={() => void handleRevokeDevice(device.deviceId)}
                        >
                          {t('settings.devicesAccess.revoke')}
                        </button>
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
      </section>

      <section className="devices-access__card" aria-labelledby="api-keys-heading">
        <h2 id="api-keys-heading">{t('settings.devicesAccess.apiKeysHeading')}</h2>
        <p className="devices-access__hint">{t('settings.devicesAccess.apiKeysHint')}</p>

        {revealedPat && (
          <div className="users-reveal" role="status" data-testid="pat-reveal-banner" {...protectedSecret}>
            <p>
              <strong>
                {t('settings.devicesAccess.newPatReveal', { name: revealedPat.name })}
              </strong>{' '}
              <code>{revealedPat.token}</code>
            </p>
            <p>{t('settings.devicesAccess.newPatCopyOnce')}</p>
            <div className="devices-access__actions">
              <button
                type="button"
                className="button button--secondary"
                onClick={() =>
                  void copyText(revealedPat.token, t('settings.devicesAccess.patTokenLabel'))
                }
              >
                {t('settings.devicesAccess.copyToken')}
              </button>
              <button
                type="button"
                className="button button--quiet"
                onClick={() => setRevealedPat(null)}
              >
                {t('settings.devicesAccess.close')}
              </button>
            </div>
          </div>
        )}

        <form className="devices-access__pat-form" onSubmit={(event) => void handleCreatePat(event)}>
          <div className="devices-access__pat-row">
            <label>
              {t('settings.devicesAccess.patNameLabel')}
              <input
                name="pat_name"
                value={patName}
                onChange={(event) => setPatName(event.target.value)}
                placeholder={t('settings.devicesAccess.patNamePlaceholder')}
                required
              />
            </label>
            <label>
              {t('settings.devicesAccess.patExpiryLabel')}
              <input
                name="expires_in_days"
                type="number"
                min={1}
                max={3650}
                value={expiresInDays}
                onChange={(event) => setExpiresInDays(event.target.value)}
                placeholder={t('settings.devicesAccess.patExpiryPlaceholder')}
              />
            </label>
          </div>

          <fieldset className="devices-access__scopes">
            <legend>{t('settings.devicesAccess.scopesLabel')}</legend>
            <div className="devices-access__scope-grid">
              {availableScopes.map((item) => (
                <label key={item.scope} className="devices-access__scope-item">
                  <input
                    type="checkbox"
                    checked={selectedScopes.includes(item.scope)}
                    onChange={() => toggleScope(item.scope)}
                  />
                  <span>
                    <code>{item.label}</code>
                    <small>{t(item.descriptionKey)}</small>
                  </span>
                </label>
              ))}
            </div>
          </fieldset>

          <button type="submit" className="button button--primary" disabled={busy}>
            {t('settings.devicesAccess.createApiKey')}
          </button>
        </form>

        {pats.length === 0 ? (
          <p className="devices-access__hint">{t('settings.devicesAccess.noApiKeys')}</p>
        ) : (
          <table className="users-table">
            <thead>
              <tr>
                <th scope="col">{t('settings.devicesAccess.colName')}</th>
                <th scope="col">{t('settings.devicesAccess.colPrefix')}</th>
                <th scope="col">{t('settings.devicesAccess.colScopes')}</th>
                <th scope="col">{t('settings.devicesAccess.colLastUsed')}</th>
                <th scope="col">{t('settings.devicesAccess.colExpiresAt')}</th>
                <th scope="col">
                  <span className="visually-hidden">{t('settings.devicesAccess.colActions')}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {pats.map((pat) => (
                <tr key={pat.credentialRef}>
                  <td>{pat.name}</td>
                  <td>
                    <code>{pat.tokenPrefix}</code>
                  </td>
                  <td>
                    <code>{pat.scopes.join(', ')}</code>
                  </td>
                  <td>{formatIsoShort(pat.lastUsedAt, locale, neverLabel)}</td>
                  <td>
                    {pat.expiresAt
                      ? formatIsoShort(pat.expiresAt, locale, neverLabel)
                      : t('settings.devicesAccess.noExpiry')}
                  </td>
                  <td className="users-table__actions">
                    <button
                      type="button"
                      className="button button--quiet button--danger"
                      disabled={busy}
                      onClick={() => void handleRevokePat(pat.credentialRef)}
                    >
                      {t('settings.devicesAccess.revoke')}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </SettingsSection>
  )
}
