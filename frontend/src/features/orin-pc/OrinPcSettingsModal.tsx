import { useCallback, useEffect, useState, type FormEvent } from 'react'
import type { ApiClient } from '../../api/client'
import { ApiError } from '../../api/errors'
import {
  ORIN_PC_MAX_PASSWORD_LENGTH,
  ORIN_PC_MIN_PASSWORD_LENGTH,
  setOrinPcPassword,
  uninstallOrinPc,
  updateOrinPcSettings,
  type OrinPcStatus,
} from '../../api/orinPc'
import { useI18n } from '../../i18n'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import { isKeyboardCaptureEvent } from '../keybindings/keyboardCapture'
import { formatOrinPcApiError } from './orinPcErrors'

export type OrinPcSettingsModalProps = {
  open: boolean
  status: OrinPcStatus
  client: ApiClient
  onClose: () => void
  onStatusChange: (next: OrinPcStatus) => void
}

export function validateLinuxPassword(
  password: string,
  confirm: string,
): 'too_short' | 'invalid_chars' | 'mismatch' | null {
  if (password.length < ORIN_PC_MIN_PASSWORD_LENGTH || password.length > ORIN_PC_MAX_PASSWORD_LENGTH) {
    return 'too_short'
  }
  if (/[\r\n\0]/.test(password)) {
    return 'invalid_chars'
  }
  if (password !== confirm) {
    return 'mismatch'
  }
  return null
}

export function OrinPcSettingsModal({
  open,
  status,
  client,
  onClose,
  onStatusChange,
}: OrinPcSettingsModalProps) {
  const protectedModal = useProtectedSurface()
  const { t } = useI18n()
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [passwordBusy, setPasswordBusy] = useState(false)
  const [passwordError, setPasswordError] = useState<string | null>(null)
  const [passwordSaved, setPasswordSaved] = useState(false)

  const [keepRunningBusy, setKeepRunningBusy] = useState(false)
  const [keepRunningError, setKeepRunningError] = useState<string | null>(null)

  const [uninstallConfirm, setUninstallConfirm] = useState('')
  const [uninstallBusy, setUninstallBusy] = useState(false)
  const [uninstallError, setUninstallError] = useState<string | null>(null)
  const [unrecognizedDistro, setUnrecognizedDistro] = useState(false)
  const [unrecognizedConfirm, setUnrecognizedConfirm] = useState('')
  const [unrecognizedBusy, setUnrecognizedBusy] = useState(false)
  const [unrecognizedError, setUnrecognizedError] = useState<string | null>(null)

  const handleClose = useCallback(() => {
    setUnrecognizedDistro(false)
    setUnrecognizedConfirm('')
    setUnrecognizedError(null)
    setUninstallError(null)
    onClose()
  }, [onClose])

  useEffect(() => {
    if (!open) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (isKeyboardCaptureEvent(event)) return
      if (event.key === 'Escape') {
        event.preventDefault()
        handleClose()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [open, handleClose])

  if (!open) return null

  const canUninstall = uninstallConfirm.trim() === 'orin-pc' && !uninstallBusy
  const canRemoveUnrecognized = unrecognizedConfirm.trim() === 'orin-pc' && !unrecognizedBusy

  const handleToggleKeepRunning = async () => {
    if (keepRunningBusy) return
    setKeepRunningBusy(true)
    setKeepRunningError(null)
    try {
      const next = await updateOrinPcSettings(client, {
        keep_running_on_exit: !status.settings.keep_running_on_exit,
      })
      onStatusChange(next)
    } catch (caught) {
      setKeepRunningError(formatOrinPcApiError(caught, t, 'common.errors.saveFailed'))
    } finally {
      setKeepRunningBusy(false)
    }
  }

  const handlePasswordSubmit = async (event: FormEvent) => {
    event.preventDefault()
    setPasswordSaved(false)
    const validation = validateLinuxPassword(password, confirmPassword)
    if (validation === 'too_short') {
      setPasswordError(t('orinPc.install.passwordTooShort'))
      return
    }
    if (validation === 'invalid_chars') {
      setPasswordError(t('orinPc.install.passwordInvalidChars'))
      return
    }
    if (validation === 'mismatch') {
      setPasswordError(t('orinPc.install.passwordMismatch'))
      return
    }

    setPasswordBusy(true)
    setPasswordError(null)
    try {
      await setOrinPcPassword(client, password)
      setPassword('')
      setConfirmPassword('')
      setPasswordSaved(true)
    } catch (caught) {
      setPasswordError(formatOrinPcApiError(caught, t, 'common.errors.saveFailed'))
    } finally {
      setPasswordBusy(false)
    }
  }

  const handleUninstallSubmit = async (event: FormEvent) => {
    event.preventDefault()
    if (!canUninstall) return
    setUninstallBusy(true)
    setUninstallError(null)
    setUnrecognizedError(null)
    try {
      const next = await uninstallOrinPc(client, uninstallConfirm.trim())
      setUninstallConfirm('')
      setUnrecognizedDistro(false)
      setUnrecognizedConfirm('')
      onStatusChange(next)
      handleClose()
    } catch (caught) {
      if (caught instanceof ApiError && caught.code === 'distro_unrecognized') {
        setUnrecognizedDistro(true)
        setUnrecognizedConfirm('')
        setUnrecognizedError(null)
        setUninstallError(null)
      } else {
        setUnrecognizedDistro(false)
        setUninstallError(formatOrinPcApiError(caught, t, 'common.errors.generic'))
      }
    } finally {
      setUninstallBusy(false)
    }
  }

  const handleRemoveUnrecognizedSubmit = async (event: FormEvent) => {
    event.preventDefault()
    if (!canRemoveUnrecognized) return
    setUnrecognizedBusy(true)
    setUnrecognizedError(null)
    try {
      const next = await uninstallOrinPc(client, unrecognizedConfirm.trim(), {
        removeUnrecognized: true,
      })
      setUninstallConfirm('')
      setUnrecognizedConfirm('')
      setUnrecognizedDistro(false)
      onStatusChange(next)
      handleClose()
    } catch (caught) {
      setUnrecognizedError(formatOrinPcApiError(caught, t, 'common.errors.generic'))
    } finally {
      setUnrecognizedBusy(false)
    }
  }

  return (
    <div
      className="orin-pc-modal-backdrop"
      data-testid="orin-pc-settings-modal"
      role="presentation"
      onClick={(event) => {
        if (event.target === event.currentTarget) handleClose()
      }}
    >
      <div
        className="orin-pc-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="orin-pc-settings-title"
        {...protectedModal}
      >
        <div className="orin-pc-modal__header">
          <h2 id="orin-pc-settings-title" className="orin-pc-modal__title">
            {t('orinPc.settingsModal.title')}
          </h2>
          <button
            type="button"
            className="orin-pc-icon-btn"
            aria-label={t('common.actions.close')}
            onClick={handleClose}
          >
            <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
              <path d="M4 4l8 8M12 4l-8 8" strokeLinecap="round" />
            </svg>
          </button>
        </div>

        <div className="orin-pc-modal__body">
          <section className="orin-pc-modal__section">
            <div className="orin-pc-modal__row">
              <div className="orin-pc-modal__row-copy">
                <span className="orin-pc-modal__label">{t('orinPc.settingsModal.keepRunningLabel')}</span>
                <p className="orin-pc-modal__hint">{t('orinPc.settingsModal.keepRunningHint')}</p>
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={status.settings.keep_running_on_exit}
                aria-label={t('orinPc.settingsModal.keepRunningLabel')}
                disabled={keepRunningBusy}
                data-testid="orin-pc-keep-running-switch"
                className={`orin-pc-switch${status.settings.keep_running_on_exit ? ' is-on' : ''}`}
                onClick={() => void handleToggleKeepRunning()}
              >
                <span className="orin-pc-switch__thumb" />
              </button>
            </div>
            {keepRunningError && <p className="orin-pc-field-error" role="alert">{keepRunningError}</p>}
          </section>

          <section className="orin-pc-modal__section">
            <h3 className="orin-pc-modal__section-title">{t('orinPc.settingsModal.passwordSectionTitle')}</h3>
            <p className="orin-pc-modal__hint">{t('orinPc.settingsModal.passwordSectionHint')}</p>
            <form className="orin-pc-form" onSubmit={(event) => void handlePasswordSubmit(event)}>
              <label className="orin-pc-field">
                <span>{t('orinPc.settingsModal.newPasswordLabel')}</span>
                <input
                  type="password"
                  autoComplete="new-password"
                  value={password}
                  onChange={(event) => {
                    setPassword(event.target.value)
                    setPasswordSaved(false)
                  }}
                  minLength={ORIN_PC_MIN_PASSWORD_LENGTH}
                  maxLength={ORIN_PC_MAX_PASSWORD_LENGTH}
                  data-testid="orin-pc-reset-password-input"
                  className="orin-pc-input"
                />
              </label>
              <label className="orin-pc-field">
                <span>{t('orinPc.settingsModal.confirmNewPasswordLabel')}</span>
                <input
                  type="password"
                  autoComplete="new-password"
                  value={confirmPassword}
                  onChange={(event) => {
                    setConfirmPassword(event.target.value)
                    setPasswordSaved(false)
                  }}
                  minLength={ORIN_PC_MIN_PASSWORD_LENGTH}
                  maxLength={ORIN_PC_MAX_PASSWORD_LENGTH}
                  data-testid="orin-pc-reset-password-confirm"
                  className="orin-pc-input"
                />
              </label>
              {passwordError && <p className="orin-pc-field-error" role="alert">{passwordError}</p>}
              {passwordSaved && (
                <p className="orin-pc-field-success" role="status">
                  {t('orinPc.settingsModal.passwordSuccess')}
                </p>
              )}
              <div className="orin-pc-form__actions">
                <button
                  type="submit"
                  disabled={passwordBusy || !password || !confirmPassword}
                  data-testid="orin-pc-reset-password-submit"
                  className="orin-pc-btn orin-pc-btn--secondary"
                >
                  {t('orinPc.settingsModal.passwordSubmit')}
                </button>
              </div>
            </form>
          </section>

          <section className="orin-pc-modal__section orin-pc-modal__section--danger">
            <h3 className="orin-pc-modal__section-title orin-pc-modal__section-title--danger">
              {t('orinPc.settingsModal.dangerTitle')}
            </h3>
            <p className="orin-pc-modal__hint">{t('orinPc.settingsModal.dangerDescription')}</p>
            <form className="orin-pc-form" onSubmit={(event) => void handleUninstallSubmit(event)}>
              <label className="orin-pc-field">
                <span>{t('orinPc.settingsModal.confirmLabel')}</span>
                <input
                  type="text"
                  value={uninstallConfirm}
                  onChange={(event) => setUninstallConfirm(event.target.value)}
                  placeholder={t('orinPc.settingsModal.confirmPlaceholder')}
                  autoComplete="off"
                  data-testid="orin-pc-uninstall-confirm-input"
                  className="orin-pc-input"
                />
              </label>
              {uninstallError && <p className="orin-pc-field-error" role="alert">{uninstallError}</p>}
              <div className="orin-pc-form__actions">
                <button
                  type="submit"
                  disabled={!canUninstall}
                  data-testid="orin-pc-uninstall-submit"
                  className="orin-pc-btn orin-pc-btn--danger"
                >
                  {t('orinPc.settingsModal.uninstallSubmit')}
                </button>
              </div>
            </form>

            {unrecognizedDistro && (
              <div
                className="orin-pc-unrecognized-box"
                data-testid="orin-pc-modal-unrecognized-distro"
                role="alert"
              >
                <div className="orin-pc-unrecognized-box__copy">
                  <h4 className="orin-pc-unrecognized-box__title">
                    {t('orinPc.unrecognizedDistro.title')}
                  </h4>
                  <p className="orin-pc-unrecognized-box__desc">
                    {t('orinPc.unrecognizedDistro.description')}
                  </p>
                </div>
                <form
                  className="orin-pc-form"
                  onSubmit={(event) => void handleRemoveUnrecognizedSubmit(event)}
                >
                  <label className="orin-pc-field">
                    <span>{t('orinPc.unrecognizedDistro.confirmLabel')}</span>
                    <input
                      type="text"
                      value={unrecognizedConfirm}
                      onChange={(event) => setUnrecognizedConfirm(event.target.value)}
                      placeholder={t('orinPc.unrecognizedDistro.confirmPlaceholder')}
                      autoComplete="off"
                      data-testid="orin-pc-modal-unrecognized-confirm-input"
                      className="orin-pc-input"
                    />
                  </label>
                  {unrecognizedError && (
                    <p
                      className="orin-pc-field-error"
                      role="alert"
                      data-testid="orin-pc-modal-unrecognized-error"
                    >
                      {unrecognizedError}
                    </p>
                  )}
                  <div className="orin-pc-form__actions">
                    <button
                      type="button"
                      className="orin-pc-btn orin-pc-btn--ghost orin-pc-btn--sm"
                      disabled={unrecognizedBusy}
                      data-testid="orin-pc-modal-unrecognized-cancel-btn"
                      onClick={() => {
                        setUnrecognizedDistro(false)
                        setUnrecognizedConfirm('')
                        setUnrecognizedError(null)
                      }}
                    >
                      {t('orinPc.unrecognizedDistro.cancel')}
                    </button>
                    <button
                      type="submit"
                      disabled={!canRemoveUnrecognized}
                      data-testid="orin-pc-modal-unrecognized-remove-btn"
                      className="orin-pc-btn orin-pc-btn--danger orin-pc-btn--sm"
                    >
                      {unrecognizedBusy
                        ? t('orinPc.unrecognizedDistro.removing')
                        : t('orinPc.unrecognizedDistro.action')}
                    </button>
                  </div>
                </form>
              </div>
            )}
          </section>
        </div>
      </div>
    </div>
  )
}
