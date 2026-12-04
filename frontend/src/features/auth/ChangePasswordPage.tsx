import { useState, type FormEvent } from 'react'
import { changePassword, type SessionState, type SessionUser } from '../../api/auth'
import type { ApiClient } from '../../api/client'
import { useI18n } from '../../i18n'
import { AuthLayout } from './AuthLayout'
import { authMessage } from './authErrors'

export function ChangePasswordPage({ client, user, required, onChanged, onCancel, onSignOut }: {
  client: ApiClient
  user: SessionUser
  required: boolean
  onChanged: (session: SessionState) => void
  onCancel?: () => void
  onSignOut: () => void
}) {
  const { t } = useI18n()
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (next !== confirmation) { setError(t('common.auth.passwordMismatch')); return }
    setBusy(true); setError(null)
    try {
      onChanged(await changePassword(client, { currentPassword: current, newPassword: next }))
    } catch (failure) {
      setError(authMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  return (
    <AuthLayout title={t('common.auth.changePasswordTitle')} lede={required ? t('common.auth.changePasswordLede') : undefined}>
      <form className="auth-form" onSubmit={(event) => void submit(event)}>
        <input type="text" name="username" autoComplete="username" value={user.username} readOnly hidden />
        <label>{t('common.auth.currentPassword')}<input name="current" type="password" autoComplete="current-password" value={current} onChange={(event) => setCurrent(event.target.value)} required /></label>
        <label>{t('common.auth.newPassword')}<input name="new" type="password" autoComplete="new-password" minLength={10} value={next} onChange={(event) => setNext(event.target.value)} required /></label>
        <label>{t('common.auth.confirmPassword')}<input name="confirmation" type="password" autoComplete="new-password" value={confirmation} onChange={(event) => setConfirmation(event.target.value)} required /></label>
        {error && <p className="auth-form__error" role="alert">{error}</p>}
        <button type="submit" className="button button--primary" disabled={busy}>{busy ? t('common.actions.saving') : t('common.auth.savePasswordButton')}</button>
        {required
          ? <button type="button" className="button button--quiet" onClick={onSignOut}>{t('common.auth.signOut')}</button>
          : <button type="button" className="button button--quiet" onClick={onCancel}>{t('common.auth.cancel')}</button>}
      </form>
    </AuthLayout>
  )
}
