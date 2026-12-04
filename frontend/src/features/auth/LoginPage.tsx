import { useState, type FormEvent } from 'react'
import { login, type SessionState } from '../../api/auth'
import type { ApiClient } from '../../api/client'
import { ApiError } from '../../api/errors'
import { useI18n } from '../../i18n'
import { AuthLayout } from './AuthLayout'
import { authMessage } from './authErrors'

export function LoginPage({ client, onSignedIn, onSetupRequired }: { client: ApiClient; onSignedIn: (session: SessionState) => void; onSetupRequired: () => void }) {
  const { t } = useI18n()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function submit(event: FormEvent) {
    event.preventDefault()
    setBusy(true); setError(null)
    try {
      onSignedIn(await login(client, { username, password }))
    } catch (failure) {
      if (failure instanceof ApiError && failure.code === 'setup_required') { onSetupRequired(); return }
      if (failure instanceof ApiError && failure.code === 'invalid_credentials') {
        setError(t('common.auth.invalidCredentials'))
      } else if (failure instanceof ApiError && failure.status === 0) {
        setError(t('common.auth.serverUnreachable'))
      } else {
        setError(authMessage(failure))
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <AuthLayout title={t('common.auth.signInTitle')} lede={t('common.auth.signInLede')}>
      <form className="auth-form" onSubmit={(event) => void submit(event)}>
        <label>{t('common.auth.username')}<input name="username" autoComplete="username" autoCapitalize="none" value={username} onChange={(event) => setUsername(event.target.value)} required /></label>
        <label>{t('common.auth.password')}<input name="password" type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} required /></label>
        {error && <p className="auth-form__error" role="alert">{error}</p>}
        <button type="submit" className="button button--primary" disabled={busy}>{busy ? t('common.auth.signingIn') : t('common.auth.signInButton')}</button>
      </form>
    </AuthLayout>
  )
}
