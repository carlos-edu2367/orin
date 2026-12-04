import { useEffect, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import type { SessionState } from '../../api/auth'
import type { ApiClient } from '../../api/client'
import { ApiError } from '../../api/errors'
import { acceptInvite, inspectInvite, type InvitePreview } from '../../api/invites'
import { LANGUAGE_PRESETS, useI18n } from '../../i18n'
import { AuthLayout } from './AuthLayout'
import { authMessage } from './authErrors'

export function slugifyUsername(raw: string): string {
  const normalized = raw
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9._-]+/g, '.')
    .replace(/^[._-]+|[._-]+$/g, '')
    .slice(0, 64)
  return normalized
}

type InviteState =
  | { status: 'loading' }
  | { status: 'invalid'; message: string }
  | { status: 'ready'; invite: InvitePreview }

export function AcceptInvitePage({
  client,
  token,
  onAccepted,
}: {
  client: ApiClient
  token: string
  onAccepted: (session: SessionState) => void
}) {
  const { t } = useI18n()
  const [inviteState, setInviteState] = useState<InviteState>({ status: 'loading' })
  const [displayName, setDisplayName] = useState('')
  const [username, setUsername] = useState('')
  const [usernameEdited, setUsernameEdited] = useState(false)
  const [uiLocale, setUiLocale] = useState('en')
  const [preferredLanguage, setPreferredLanguage] = useState('auto')
  const [password, setPassword] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [loadedToken, setLoadedToken] = useState(token)
  if (token !== loadedToken) {
    setLoadedToken(token)
    setInviteState({ status: 'loading' })
    setError(null)
  }

  useEffect(() => {
    const controller = new AbortController()
    inspectInvite(client, token, controller.signal)
      .then((invite) => {
        if (controller.signal.aborted) return
        setInviteState({ status: 'ready', invite })
        const initialName = invite.suggestedDisplayName ?? ''
        setDisplayName(initialName)
        setUsername(initialName ? slugifyUsername(initialName) : '')
        setUsernameEdited(false)
        setUiLocale(invite.defaultUiLocale === 'pt-BR' ? 'pt-BR' : 'en')
        setPreferredLanguage(invite.defaultPreferredLanguage || 'auto')
      })
      .catch((failure: unknown) => {
        if (controller.signal.aborted) return
        const isInvalidInvite =
          failure instanceof ApiError &&
          (failure.code === 'invite_unavailable' || failure.code === 'invite_not_found')
        setInviteState({
          status: 'invalid',
          message: isInvalidInvite ? t('common.auth.inviteInvalid') : authMessage(failure),
        })
      })
    return () => controller.abort()
  }, [client, token, t])

  function handleDisplayNameChange(next: string) {
    setDisplayName(next)
    if (!usernameEdited) {
      setUsername(slugifyUsername(next))
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (inviteState.status !== 'ready') return
    if (password.length < 10) {
      setError(t('common.errors.generic'))
      return
    }
    if (password !== confirmation) {
      setError(t('common.auth.passwordMismatch'))
      return
    }
    const cleanUsername = username.trim().toLowerCase()
    if (cleanUsername.length < 3) {
      setError(t('common.errors.generic'))
      return
    }
    setBusy(true)
    setError(null)
    try {
      const session = await acceptInvite(client, token, {
        username: cleanUsername,
        password,
        displayName: displayName.trim() || undefined,
        uiLocale,
        preferredLanguage: preferredLanguage.trim() || 'auto',
        experienceMode: 'auto',
      })
      if (inviteState.invite.useSharedAiPool && typeof window !== 'undefined') {
        try {
          window.localStorage.setItem('agentos.provider', 'auto')
          window.localStorage.setItem('agentos.model', 'auto')
        } catch {
          // Ignore storage restrictions.
        }
      }
      onAccepted(session)
    } catch (failure) {
      setError(authMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  if (inviteState.status === 'loading') {
    return (
      <AuthLayout title={t('common.auth.inviteTitle')} lede={t('common.auth.inviteChecking')}>
        <p className="auth-card__lede" aria-busy="true">{t('common.status.loading')}</p>
      </AuthLayout>
    )
  }

  if (inviteState.status === 'invalid') {
    return (
      <AuthLayout title={t('common.auth.inviteTitle')} lede={t('common.auth.inviteInvalid')}>
        <p className="auth-form__error" role="alert">{inviteState.message}</p>
        <div className="auth-card__actions">
          <Link className="button button--secondary" to="/login">{t('common.auth.signInButton')}</Link>
        </div>
      </AuthLayout>
    )
  }

  const { invite } = inviteState
  const presetValues = new Set<string>(LANGUAGE_PRESETS.map((item) => item.code))
  const selectedPreset = presetValues.has(preferredLanguage) ? preferredLanguage : '__custom__'

  return (
    <AuthLayout
      title={t('common.auth.inviteTitle')}
      lede={invite.useSharedAiPool ? t('common.auth.inviteSharedPoolReady') : t('common.auth.inviteLede')}
    >
      <form className="auth-form" onSubmit={(event) => void submit(event)}>
        <label>
          {t('common.auth.displayName')}
          <input
            name="display_name"
            autoComplete="name"
            value={displayName}
            onChange={(event) => handleDisplayNameChange(event.target.value)}
            placeholder={t('onboarding.step1.namePlaceholder')}
            required
          />
        </label>

        <label>
          {t('common.auth.username')}
          <input
            name="username"
            autoComplete="username"
            autoCapitalize="none"
            spellCheck={false}
            value={username}
            onChange={(event) => {
              setUsernameEdited(true)
              setUsername(event.target.value)
            }}
            placeholder={t('common.auth.username')}
            required
          />
        </label>

        <label>
          {t('common.language.uiLabel')}
          <select
            name="ui_locale"
            value={uiLocale}
            onChange={(event) => setUiLocale(event.target.value)}
          >
            <option value="en">{t('common.language.english')}</option>
            <option value="pt-BR">{t('common.language.portugueseBrazil')}</option>
          </select>
        </label>

        <label>
          {t('common.language.responseLabel')}
          <select
            name="preferred_language_preset"
            value={selectedPreset}
            onChange={(event) => {
              if (event.target.value !== '__custom__') {
                setPreferredLanguage(event.target.value)
              }
            }}
          >
            {LANGUAGE_PRESETS.map((option) => (
              <option key={option.code} value={option.code}>
                {option.code === 'auto'
                  ? t('common.language.autoMatch')
                  : option.nativeLabel === option.englishLabel
                    ? option.nativeLabel
                    : `${option.nativeLabel} — ${option.englishLabel}`}
              </option>
            ))}
            <option value="__custom__">{t('common.status.custom')}</option>
          </select>
        </label>

        <label>
          {t('common.language.customHint')}
          <input
            name="preferred_language"
            value={preferredLanguage}
            onChange={(event) => setPreferredLanguage(event.target.value)}
            placeholder={t('common.language.customPlaceholder')}
            required
          />
        </label>

        <label>
          {t('common.auth.password')}
          <input
            name="password"
            type="password"
            autoComplete="new-password"
            minLength={10}
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            required
          />
        </label>

        <label>
          {t('common.auth.confirmPassword')}
          <input
            name="confirmation"
            type="password"
            autoComplete="new-password"
            value={confirmation}
            onChange={(event) => setConfirmation(event.target.value)}
            required
          />
        </label>

        {invite.useSharedAiPool && (
          <p className="auth-card__notice" role="note">
            {t('common.auth.inviteSharedPoolReady')}
          </p>
        )}

        {error && <p className="auth-form__error" role="alert">{error}</p>}

        <button type="submit" className="button button--primary" disabled={busy}>
          {busy ? t('common.auth.inviteAccepting') : t('common.auth.inviteAcceptButton')}
        </button>
      </form>
    </AuthLayout>
  )
}
