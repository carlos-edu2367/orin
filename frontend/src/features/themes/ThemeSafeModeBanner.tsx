import { useCallback, useState, useSyncExternalStore } from 'react'
import type { ApiClient } from '../../api/client'
import { updateActiveThemes, type ActiveThemesResponse } from '../../api/themes'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import { useI18n, type TranslateFn } from '../../i18n'
import { openThemeEditor } from './editor/contract'
import { deactivateSafeMode, hideSafeModeBanner } from './runtime/safeMode'
import { themeRuntimeStore, type ThemeErrorNotice } from './runtime/store'

export type ThemeSafeModeBannerProps = {
  client?: ApiClient
  /** Whether a session is authenticated and allowed to call PUT /v1/themes/active. */
  canResetOnServer?: boolean
}

function errorTitleForNotice(
  notice: ThemeErrorNotice,
  t: TranslateFn,
): string {
  if (notice.code === 'missing') return t('common.themeError.missingTitle')
  if (notice.code === 'compile_failed') {
    return t('common.themeError.compileTitle', { name: notice.themeName || notice.ref })
  }
  return t('common.themeError.invalidTitle')
}

function buildResetRefsForError(
  currentRefs: ActiveThemesResponse['refs'] | undefined,
  brokenRef: string,
): ActiveThemesResponse['refs'] {
  if (!currentRefs) {
    return { general: null, chat: null, code: null, pulse: null }
  }
  return {
    general: currentRefs.general === brokenRef ? null : currentRefs.general,
    chat: currentRefs.chat === brokenRef ? null : currentRefs.chat,
    code: currentRefs.code === brokenRef ? null : currentRefs.code,
    pulse: currentRefs.pulse === brokenRef ? null : currentRefs.pulse,
  }
}

/**
 * Protected recovery banner for Theme Safe Mode (`Ctrl+Alt+Shift+0` / `?theme=safe`) and
 * broken/missing theme notices (Spec Section 11).
 *
 * Rendered inside `.app-banner-stack` at the top-right alongside `UpdateBanner` so both
 * stack cleanly without overlapping each other or covering the composer/send button.
 * "Edit" opens the editor on the person's theme and keeps safe mode on: the app stays usable while the theme is fixed.
 */
export function ThemeSafeModeBanner({
  client,
  canResetOnServer = true,
}: ThemeSafeModeBannerProps) {
  const { t } = useI18n()
  const protectedAttrs = useProtectedSurface({ position: 'preserve', zIndex: 'preserve' })
  const snapshot = useSyncExternalStore(
    themeRuntimeStore.subscribe,
    themeRuntimeStore.getSnapshot,
    themeRuntimeStore.getSnapshot,
  )
  const [resetting, setResetting] = useState(false)
  const [resetFailed, setResetFailed] = useState(false)

  const isSafeMode = snapshot.safeMode
  const errorNotice = !isSafeMode ? snapshot.errorNotice : null
  const refs = snapshot.active?.refs
  const editableRef = isSafeMode
    ? (refs?.[snapshot.scope] ?? refs?.general)
    : (errorNotice?.code === 'missing' ? null : errorNotice?.ref)
  // Examples are read-only and a missing theme has nothing to open
  const editableThemeId = editableRef?.startsWith('custom:') ? editableRef.slice('custom:'.length) : null

  const handleResetToDefault = useCallback(async () => {
    if (!client || resetting) return
    setResetting(true)
    setResetFailed(false)
    try {
      // Safe mode resets all 4 scopes; an error notice resets ONLY scopes referencing the broken theme
      const refs: ActiveThemesResponse['refs'] = isSafeMode
        ? { general: null, chat: null, code: null, pulse: null }
        : errorNotice
          ? buildResetRefsForError(snapshot.active?.refs, errorNotice.ref)
          : { general: null, chat: null, code: null, pulse: null }
      const updated = await updateActiveThemes(client, { refs })
      themeRuntimeStore.syncFromServer(updated)
      if (isSafeMode) {
        deactivateSafeMode()
      }
    } catch {
      setResetFailed(true)
    } finally {
      setResetting(false)
    }
  }, [client, errorNotice, isSafeMode, resetting, snapshot.active])

  if ((!isSafeMode && !errorNotice) || (isSafeMode && snapshot.safeModeBannerHidden)) {
    return null
  }

  const eyebrow = isSafeMode ? t('common.themeSafeMode.eyebrow') : t('common.themeError.eyebrow')
  const title = isSafeMode
    ? t('common.themeSafeMode.title')
    : errorTitleForNotice(errorNotice!, t)
  const hint = isSafeMode
    ? (resetFailed ? t('common.themeSafeMode.resetFailed') : t('common.themeSafeMode.hint'))
    : (resetFailed ? t('common.themeSafeMode.resetFailed') : t('common.themeError.hint'))

  return (
    <aside
      {...protectedAttrs}
      className="update-banner theme-recovery-banner"
      role="alert"
      aria-label={eyebrow}
      data-testid={isSafeMode ? 'theme-safe-mode-banner' : 'theme-error-banner'}
    >
      <div className="update-banner__copy">
        <span className="update-banner__eyebrow">{eyebrow}</span>
        <strong>{title}</strong>
        <span className="update-banner__hint">{hint}</span>
      </div>
      <div className="update-banner__controls">
        {isSafeMode && (
          <button
            type="button"
            className="button button--primary"
            data-testid="theme-safe-mode-reactivate"
            onClick={() => {
              setResetFailed(false)
              deactivateSafeMode()
            }}
          >
            {t('common.themeSafeMode.reactivate')}
          </button>
        )}
        {client && canResetOnServer && editableThemeId && (
          <button
            type="button"
            className="button button--quiet"
            data-testid="theme-safe-mode-edit"
            onClick={() => openThemeEditor(editableThemeId)}
          >
            {t('themeGallery.actions.edit')}
          </button>
        )}
        {client && canResetOnServer && (
          <button
            type="button"
            className="button button--quiet"
            data-testid={isSafeMode ? 'theme-safe-mode-reset' : 'theme-error-reset'}
            disabled={resetting}
            onClick={() => { void handleResetToDefault() }}
          >
            {resetting
              ? t('common.themeSafeMode.resetting')
              : t(isSafeMode ? 'common.themeSafeMode.resetToDefault' : 'common.themeError.resetToDefault')}
          </button>
        )}
        {(isSafeMode || errorNotice) && (
          <button
            type="button"
            className="update-banner__close"
            data-testid={isSafeMode ? 'theme-safe-mode-hide' : 'theme-error-dismiss'}
            aria-label={isSafeMode ? t('common.themeSafeMode.hide') : t('common.themeError.dismiss')}
            title={isSafeMode ? t('common.themeSafeMode.hide') : t('common.themeError.dismiss')}
            onClick={() => {
              if (isSafeMode) {
                hideSafeModeBanner()
              } else {
                themeRuntimeStore.dismissErrorNotice()
              }
            }}
          >
            ×
          </button>
        )}
      </div>
    </aside>
  )
}
