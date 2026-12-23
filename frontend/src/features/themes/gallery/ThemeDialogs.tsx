import { useEffect, useRef, useState, type FormEvent, type RefObject } from 'react'
import { createPortal } from 'react-dom'
import { useI18n } from '../../../i18n'
import { isKeyboardCaptureEvent } from '../../keybindings/keyboardCapture'
import type { ThemeScope } from '../engine/types'
import {
  THEME_NAME_MAX_LENGTH,
  getScopeTranslationKey,
  isValidThemeName,
} from './helpers'

function getFocusableElements(container: HTMLElement): HTMLElement[] {
  return Array.from(
    container.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
    ),
  )
}

function useDialogFocusTrap(
  open: boolean,
  dialogRef: RefObject<HTMLDivElement | null>,
  initialFocusRef: RefObject<HTMLElement | null>,
  returnFocusTo: HTMLElement | null,
  fallbackFocusRef: RefObject<HTMLElement | null> | undefined,
  onClose: () => void,
) {
  // Read through a ref: a new callback on each render must not run the effect again and move the focus
  const onCloseRef = useRef(onClose)
  useEffect(() => {
    onCloseRef.current = onClose
  }, [onClose])

  useEffect(() => {
    if (!open) return

    const fallbackEl = fallbackFocusRef?.current ?? null
    initialFocusRef.current?.focus()

    const onKeyDown = (event: KeyboardEvent) => {
      if (isKeyboardCaptureEvent(event)) return
      if (event.key === 'Escape') {
        event.preventDefault()
        onCloseRef.current()
        return
      }
      if (event.key === 'Tab' && dialogRef.current) {
        const focusables = getFocusableElements(dialogRef.current)
        if (focusables.length === 0) return
        const first = focusables[0]
        const last = focusables[focusables.length - 1]
        if (event.shiftKey) {
          if (document.activeElement === first || document.activeElement === dialogRef.current || !dialogRef.current.contains(document.activeElement)) {
            event.preventDefault()
            last.focus()
          }
        } else if (document.activeElement === last || !dialogRef.current.contains(document.activeElement)) {
          event.preventDefault()
          first.focus()
        }
      }
    }

    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      if (returnFocusTo && returnFocusTo.isConnected) {
        returnFocusTo.focus()
      } else if (fallbackEl && fallbackEl.isConnected) {
        fallbackEl.focus()
      }
    }
  }, [open, dialogRef, initialFocusRef, returnFocusTo, fallbackFocusRef])
}

export type DeleteThemeDialogProps = {
  themeName: string
  activeScopes: readonly ThemeScope[]
  busy: boolean
  returnFocusTo: HTMLElement | null
  fallbackFocusRef?: RefObject<HTMLElement | null>
  onCancel: () => void
  onConfirm: () => void
}

export function DeleteThemeDialog({
  themeName,
  activeScopes,
  busy,
  returnFocusTo,
  fallbackFocusRef,
  onCancel,
  onConfirm,
}: DeleteThemeDialogProps) {
  const { t } = useI18n()
  const dialogRef = useRef<HTMLDivElement>(null)
  const cancelBtnRef = useRef<HTMLButtonElement>(null)

  useDialogFocusTrap(true, dialogRef, cancelBtnRef, returnFocusTo, fallbackFocusRef, onCancel)

  const modesLabel = activeScopes.map((scope) => t(getScopeTranslationKey(scope))).join(', ')

  return createPortal(
    <div
      className="session-dialog__backdrop"
      data-testid="theme-delete-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !busy) {
          onCancel()
        }
      }}
    >
      <div
        ref={dialogRef}
        className="session-dialog theme-gallery__dialog"
        tabIndex={-1}
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="theme-delete-dialog-title"
        aria-describedby="theme-delete-dialog-desc"
        data-testid="theme-delete-dialog"
      >
        <h2 id="theme-delete-dialog-title">{t('themeGallery.dialogs.deleteTitle')}</h2>
        <p id="theme-delete-dialog-desc">
          {t('themeGallery.dialogs.deleteMessage', { name: themeName })}
        </p>
        {activeScopes.length > 0 && (
          <p className="theme-gallery__dialog-warn" data-testid="theme-delete-in-use-warning">
            {t('themeGallery.dialogs.deleteInUseWarning', { modes: modesLabel })}
          </p>
        )}
        <div className="session-dialog__actions">
          <button
            ref={cancelBtnRef}
            type="button"
            className="button button--secondary"
            data-testid="theme-delete-cancel"
            disabled={busy}
            onClick={onCancel}
          >
            {t('themeGallery.actions.cancel')}
          </button>
          <button
            type="button"
            className="button button--danger"
            data-testid="theme-delete-confirm"
            disabled={busy}
            onClick={onConfirm}
          >
            {busy ? t('themeGallery.dialogs.deleting') : t('themeGallery.dialogs.deleteConfirm')}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  )
}

export type RenameThemeDialogProps = {
  initialName: string
  busy: boolean
  returnFocusTo: HTMLElement | null
  onCancel: () => void
  onSubmit: (nextName: string) => void
}

export function RenameThemeDialog({
  initialName,
  busy,
  returnFocusTo,
  onCancel,
  onSubmit,
}: RenameThemeDialogProps) {
  const { t } = useI18n()
  const [name, setName] = useState(initialName)
  const [validationError, setValidationError] = useState(false)
  const dialogRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)

  useDialogFocusTrap(true, dialogRef, inputRef, returnFocusTo, undefined, onCancel)

  function handleSubmit(event: FormEvent) {
    event.preventDefault()
    if (busy) return
    if (!isValidThemeName(name)) {
      setValidationError(true)
      return
    }
    setValidationError(false)
    onSubmit(name.trim())
  }

  return createPortal(
    <div
      className="session-dialog__backdrop"
      data-testid="theme-rename-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !busy) {
          onCancel()
        }
      }}
    >
      <div
        ref={dialogRef}
        className="session-dialog theme-gallery__dialog"
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-labelledby="theme-rename-dialog-title"
        data-testid="theme-rename-dialog"
      >
        <h2 id="theme-rename-dialog-title">{t('themeGallery.dialogs.renameTitle')}</h2>
        <form className="theme-gallery__rename-form" onSubmit={handleSubmit}>
          <label className="unified-hub__label" htmlFor="theme-rename-input">
            {t('themeGallery.dialogs.renameLabel')}
          </label>
          <input
            ref={inputRef}
            id="theme-rename-input"
            type="text"
            className="unified-hub__input"
            data-testid="theme-rename-input"
            maxLength={THEME_NAME_MAX_LENGTH}
            value={name}
            disabled={busy}
            onChange={(event) => {
              setName(event.target.value)
              if (validationError) setValidationError(false)
            }}
          />
          {validationError && (
            <p className="theme-gallery__field-error" role="alert">
              {t('themeGallery.errors.renameInvalid')}
            </p>
          )}
          <div className="session-dialog__actions">
            <button
              type="button"
              className="button button--secondary"
              data-testid="theme-rename-cancel"
              disabled={busy}
              onClick={onCancel}
            >
              {t('themeGallery.actions.cancel')}
            </button>
            <button
              type="submit"
              className="button button--primary"
              data-testid="theme-rename-submit"
              disabled={busy}
            >
              {busy ? t('themeGallery.dialogs.renaming') : t('themeGallery.actions.save')}
            </button>
          </div>
        </form>
      </div>
    </div>,
    document.body,
  )
}
