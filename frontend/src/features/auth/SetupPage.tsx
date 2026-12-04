import { useState, type FormEvent } from 'react'
import { setupInstance, updatePreferences, type SessionState } from '../../api/auth'
import type { ApiClient } from '../../api/client'
import { createPairingCode, type PairingCode } from '../../api/devices'
import { setSessionCsrf } from '../../api/session'
import { SHARED_POOL_PROVIDERS, upsertAdminSharedPoolProvider } from '../../api/sharedPool'
import { QrCodeSvg } from '../../components/QrCodeSvg'
import { useI18n } from '../../i18n'
import { AuthLayout } from './AuthLayout'
import { authMessage } from './authErrors'

export function SetupPage({ client, onReady }: { client: ApiClient; onReady: (session: SessionState) => void }) {
  const { t } = useI18n()
  const [token, setToken] = useState('')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [uiLocale, setUiLocale] = useState('')
  const [preferredLanguage, setPreferredLanguage] = useState('')
  const [openQuickSetup, setOpenQuickSetup] = useState(false)
  const [createdSession, setCreatedSession] = useState<SessionState | null>(null)

  // Optional step 2 state: Shared AI Pool + Mobile QR Pairing
  const [poolProvider, setPoolProvider] = useState<string>('openrouter')
  const [poolApiKey, setPoolApiKey] = useState('')
  const [poolSaved, setPoolSaved] = useState(false)
  const [pairing, setPairing] = useState<PairingCode | null>(null)

  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function submitAdmin(event: FormEvent) {
    event.preventDefault()
    if (password !== confirmation) { setError(t('common.auth.passwordMismatch')); return }
    setBusy(true)
    setError(null)
    try {
      let session = await setupInstance(client, { token: token.trim(), username, password })
      const trimmedLocale = uiLocale.trim()
      const trimmedLang = preferredLanguage.trim()
      if (trimmedLocale || trimmedLang) {
        setSessionCsrf(session.csrfToken ?? undefined)
        const updatedUser = await updatePreferences(client, {
          ...(trimmedLocale ? { uiLocale: trimmedLocale } : {}),
          ...(trimmedLang ? { preferredLanguage: trimmedLang } : {}),
        })
        session = { ...session, user: updatedUser }
      }
      if (openQuickSetup) {
        setSessionCsrf(session.csrfToken ?? undefined)
        setCreatedSession(session)
      } else {
        onReady(session)
      }
    } catch (failure) {
      setError(authMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  async function saveFirstSharedKey(event: FormEvent) {
    event.preventDefault()
    if (!poolApiKey.trim()) return
    setBusy(true)
    setError(null)
    try {
      await upsertAdminSharedPoolProvider(client, poolProvider, {
        apiKey: poolApiKey.trim(),
        enabled: true,
      })
      setPoolSaved(true)
      setPoolApiKey('')
    } catch (failure) {
      setError(authMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  async function generateSetupQr() {
    setBusy(true)
    setError(null)
    try {
      setPairing(await createPairingCode(client))
    } catch (failure) {
      setError(authMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  if (createdSession) {
    return (
      <AuthLayout
        title={t('settings.privacyServer.serverAdminTitle')}
        lede={t('settings.privacyServer.serverAdminDescription')}
      >
        <div className="setup-quick">
          <form className="auth-form" onSubmit={(event) => void saveFirstSharedKey(event)}>
            <label>
              {t('settings.aiModels.sharedPoolTitle')}
              <select value={poolProvider} onChange={(event) => setPoolProvider(event.target.value)}>
                {SHARED_POOL_PROVIDERS.map((item) => (
                  <option key={item} value={item}>{item}</option>
                ))}
              </select>
            </label>
            <label>
              {t('onboarding.step2.apiKeyLabel')}
              <input
                type="password"
                autoComplete="off"
                value={poolApiKey}
                onChange={(event) => setPoolApiKey(event.target.value)}
                placeholder={t('onboarding.step2.apiKeyPlaceholder')}
              />
            </label>
            <button type="submit" className="button button--secondary" disabled={busy || !poolApiKey.trim()}>
              {t('common.actions.save')}
            </button>
          </form>
          {poolSaved && <p className="auth-card__notice" role="status">{t('common.actions.saved')}</p>}

          <div className="setup-quick__qr">
            <button type="button" className="button button--secondary" disabled={busy} onClick={() => void generateSetupQr()}>
              {t('settings.channelsMobile.pairDeviceButton')}
            </button>
            {pairing && (
              <div className="setup-quick__qr-box">
                <QrCodeSvg value={pairing.qrPayload} size={160} label={t('settings.channelsMobile.pairDeviceButton')} />
                <code className="qr-code__payload">{pairing.qrPayload}</code>
              </div>
            )}
          </div>

          {error && <p className="auth-form__error" role="alert">{error}</p>}

          <button type="button" className="button button--primary" onClick={() => onReady(createdSession)}>
            {t('onboarding.step3.finishButton')}
          </button>
        </div>
      </AuthLayout>
    )
  }

  return (
    <AuthLayout title={t('common.auth.setupTitle')} lede={t('common.auth.setupLede')}>
      <form className="auth-form" onSubmit={(event) => void submitAdmin(event)}>
        <label>{t('common.auth.setupToken')}<input name="token" autoComplete="off" autoCapitalize="none" spellCheck={false} value={token} onChange={(event) => setToken(event.target.value)} required /></label>
        <label>{t('common.auth.username')}<input name="username" autoComplete="username" autoCapitalize="none" value={username} onChange={(event) => setUsername(event.target.value)} required /></label>
        <label>{t('common.auth.password')}<input name="password" type="password" autoComplete="new-password" minLength={10} value={password} onChange={(event) => setPassword(event.target.value)} required /></label>
        <label>{t('common.auth.confirmPassword')}<input name="confirmation" type="password" autoComplete="new-password" value={confirmation} onChange={(event) => setConfirmation(event.target.value)} required /></label>

        <details className="auth-form__optional">
          <summary>{t('common.actions.showAdvanced')}</summary>
          <div className="auth-form__optional-body">
            <label>
              {t('common.language.uiLabel')}
              <select name="ui_locale" value={uiLocale} onChange={(event) => setUiLocale(event.target.value)}>
                <option value="">{t('common.status.default')}</option>
                <option value="pt-BR">{t('common.language.portugueseBrazil')}</option>
                <option value="en">{t('common.language.english')}</option>
              </select>
            </label>
            <label>
              {t('common.language.responseLabel')}
              <input
                name="preferred_language"
                value={preferredLanguage}
                onChange={(event) => setPreferredLanguage(event.target.value)}
                placeholder={t('common.language.customPlaceholder')}
              />
            </label>
            <label className="auth-form__checkbox">
              <input
                type="checkbox"
                checked={openQuickSetup}
                onChange={(event) => setOpenQuickSetup(event.target.checked)}
              />
              <span>{t('settings.privacyServer.serverAdminDescription')}</span>
            </label>
          </div>
        </details>

        {error && <p className="auth-form__error" role="alert">{error}</p>}
        <button type="submit" className="button button--primary" disabled={busy}>{busy ? t('common.auth.creatingAdmin') : t('common.auth.createAdminButton')}</button>
      </form>
    </AuthLayout>
  )
}
