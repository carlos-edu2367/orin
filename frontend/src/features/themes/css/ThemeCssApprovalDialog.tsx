import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import type { ApiClient } from '../../../api/client'
import { ApiError } from '../../../api/errors'
import {
  approveThemeCss,
  checkThemeCss,
  getActiveThemes,
  type ThemeCssCheckResponse,
  type ThemeDetail,
} from '../../../api/themes'
import { OrinProtectedSeal, ProtectedSurface } from '../../../components/ProtectedSurface'
import { useI18n } from '../../../i18n'
import { isKeyboardCaptureEvent } from '../../keybindings/keyboardCapture'
import { notifyThemeListChanged } from '../editor/contract'
import { themeRuntimeStore } from '../runtime/store'
import { computeCssSha256Hex } from './sha256'
import { revealHiddenChars } from './visibleControls'
import { ThemeCssCheckSummary } from './ThemeCssCheckSummary'
import { ThemeCssPreviewFrame } from './ThemeCssPreviewFrame'
import './themeCss.css'

export interface ThemeCssApprovalDialogProps {
  readonly client: ApiClient
  readonly themeId: string
  readonly themeName: string
  readonly returnFocusTo?: HTMLElement | null
  readonly onClose: () => void
  readonly onApproved?: (detail: ThemeDetail) => void
}

function getFocusableElements(container: HTMLElement): HTMLElement[] {
  return Array.from(
    container.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
    ),
  )
}

export function ThemeCssApprovalDialog({
  client,
  themeId,
  themeName,
  returnFocusTo = null,
  onClose,
  onApproved,
}: ThemeCssApprovalDialogProps) {
  const { t } = useI18n()
  const titleId = useId()
  const subtitleId = useId()
  const dialogRef = useRef<HTMLDivElement>(null)
  const cancelBtnRef = useRef<HTMLButtonElement>(null)
  const onCloseRef = useRef(onClose)
  const loadControllerRef = useRef<AbortController | null>(null)

  const [loading, setLoading] = useState(true)
  const [reloadNonce, setReloadNonce] = useState(0)
  const [checkResult, setCheckResult] = useState<ThemeCssCheckResponse | null>(null)
  const [displayedSource, setDisplayedSource] = useState<string | null>(null)
  const [verifiedHash, setVerifiedHash] = useState<string | null>(null)
  const [loadError, setLoadError] = useState(false)
  const [approving, setApproving] = useState(false)
  const [conflict, setConflict] = useState(false)
  const [approveError, setApproveError] = useState(false)

  useEffect(() => {
    onCloseRef.current = onClose
  }, [onClose])

  const requestReload = useCallback(() => {
    setLoading(true)
    setLoadError(false)
    setConflict(false)
    setApproveError(false)
    setDisplayedSource(null)
    setVerifiedHash(null)
    setReloadNonce((n) => n + 1)
  }, [])

  useEffect(() => {
    loadControllerRef.current?.abort()
    const controller = new AbortController()
    loadControllerRef.current = controller

    let cancelled = false

    const loadReview = async () => {
      try {
        // Single atomic request: POST /css/check without inline `css` returns both `source`
        // and `css_sha256` from one locked server read.
        const result = await checkThemeCss(client, themeId, {}, controller.signal)
        if (cancelled || controller.signal.aborted) return

        // No pending CSS on this theme
        if (!result.css_sha256) {
          setCheckResult(result)
          setDisplayedSource(null)
          setVerifiedHash(null)
          setConflict(false)
          setLoadError(false)
          setLoading(false)
          return
        }

        // Fail closed: never allow approving when original source text is missing
        if (typeof result.source !== 'string' || result.source.length === 0) {
          setCheckResult(null)
          setDisplayedSource(null)
          setVerifiedHash(null)
          setConflict(false)
          setLoadError(true)
          setLoading(false)
          return
        }

        // Recompute SHA-256 of the exact text that will be rendered to the person
        const computedHash = await computeCssSha256Hex(result.source)
        if (cancelled || controller.signal.aborted) return

        setCheckResult(result)
        setDisplayedSource(result.source)
        setLoadError(false)

        if (!computedHash || computedHash !== result.css_sha256.toLowerCase()) {
          // Displayed text does not match the claimed hash: disable Approve and require reload
          setVerifiedHash(null)
          setConflict(true)
          setLoading(false)
          return
        }

        setVerifiedHash(computedHash)
        setConflict(false)
        setLoading(false)
      } catch (error: unknown) {
        if (cancelled || controller.signal.aborted) return
        if (error instanceof DOMException && error.name === 'AbortError') return
        setLoadError(true)
        setCheckResult(null)
        setDisplayedSource(null)
        setVerifiedHash(null)
        setConflict(false)
        setLoading(false)
      }
    }

    void loadReview()

    return () => {
      cancelled = true
      controller.abort()
    }
  }, [client, reloadNonce, themeId])

  useEffect(() => {
    cancelBtnRef.current?.focus()

    const handleKeyDown = (event: KeyboardEvent) => {
      if (isKeyboardCaptureEvent(event)) return
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        onCloseRef.current()
        return
      }
      if (event.key === 'Tab' && dialogRef.current) {
        const focusables = getFocusableElements(dialogRef.current)
        if (focusables.length === 0) return
        const first = focusables[0]
        const last = focusables[focusables.length - 1]
        if (event.shiftKey) {
          if (
            document.activeElement === first ||
            document.activeElement === dialogRef.current ||
            !dialogRef.current.contains(document.activeElement)
          ) {
            event.preventDefault()
            last.focus()
          }
        } else if (
          document.activeElement === last ||
          !dialogRef.current.contains(document.activeElement)
        ) {
          event.preventDefault()
          first.focus()
        }
      }
    }

    document.addEventListener('keydown', handleKeyDown, true)
    return () => {
      document.removeEventListener('keydown', handleKeyDown, true)
      if (returnFocusTo && returnFocusTo.isConnected) {
        returnFocusTo.focus()
      }
    }
  }, [returnFocusTo])

  const canApprove =
    !loading &&
    !approving &&
    !loadError &&
    !conflict &&
    displayedSource !== null &&
    displayedSource.length > 0 &&
    verifiedHash !== null &&
    checkResult !== null &&
    checkResult.css_sha256 !== null &&
    verifiedHash === checkResult.css_sha256.toLowerCase()

  async function handleApprove() {
    if (!canApprove || !verifiedHash || !displayedSource) return
    setApproving(true)
    setConflict(false)
    setApproveError(false)
    try {
      // Approve strictly the SHA-256 computed in the browser from the exact displayed text
      const approved = await approveThemeCss(client, themeId, verifiedHash)
      notifyThemeListChanged()
      try {
        const fresh = await getActiveThemes(client)
        themeRuntimeStore.syncFromServer(fresh)
      } catch {
        // Ignore transient refresh failure; ThemeScopeBridge reconciles active themes
      }
      onApproved?.(approved)
      onClose()
    } catch (error) {
      if (error instanceof ApiError && (error.status === 409 || error.code === 'theme_conflict')) {
        setConflict(true)
      } else {
        setApproveError(true)
      }
    } finally {
      setApproving(false)
    }
  }

  const content = (
    <div
      className="session-dialog__backdrop"
      data-testid="theme-css-approval-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !approving) {
          onClose()
        }
      }}
    >
      <ProtectedSurface
        as="div"
        elementRef={dialogRef}
        className="session-dialog theme-css-approval__dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={subtitleId}
        tabIndex={-1}
        data-testid="theme-css-approval-dialog"
      >
        <div className="theme-css-approval__header">
          <div className="theme-css-approval__title-row">
            <h2 id={titleId} className="theme-css-approval__title">
              {t('themeCss.approval.title', { name: themeName })}
            </h2>
            <OrinProtectedSeal />
          </div>
          <p id={subtitleId} className="theme-css-approval__subtitle">
            {t('themeCss.approval.subtitle')}
          </p>
        </div>

        <div className="theme-css-approval__body">
          {loading ? (
            <p className="theme-css__empty-note" role="status" data-testid="theme-css-approval-loading">
              {t('themeCss.approval.loading')}
            </p>
          ) : loadError ? (
            <div className="theme-css__status-banner is-danger" role="alert" data-testid="theme-css-approval-load-error">
              <p>{t('themeCss.approval.loadFailed')}</p>
              <div className="theme-css__status-actions">
                <button
                  type="button"
                  className="button button--secondary"
                  data-testid="theme-css-approval-retry"
                  onClick={requestReload}
                >
                  {t('themeCss.approval.reloadReview')}
                </button>
              </div>
            </div>
          ) : !checkResult?.css_sha256 ? (
            <p className="theme-css__empty-note" role="status" data-testid="theme-css-approval-empty">
              {t('themeCss.approval.noCssPending')}
            </p>
          ) : (
            <>
              {conflict && (
                <div className="theme-css__status-banner is-warn" role="alert" data-testid="theme-css-approval-conflict">
                  <p>{t('themeCss.approval.conflictNotice')}</p>
                  <div className="theme-css__status-actions">
                    <button
                      type="button"
                      className="button button--secondary"
                      data-testid="theme-css-approval-reload"
                      onClick={requestReload}
                    >
                      {t('themeCss.approval.reloadReview')}
                    </button>
                  </div>
                </div>
              )}

              {approveError && (
                <div className="theme-css__status-banner is-danger" role="alert" data-testid="theme-css-approval-error">
                  <p>{t('themeCss.approval.approveFailed')}</p>
                </div>
              )}

              <ThemeCssCheckSummary result={checkResult} testIdPrefix="theme-css-approval" />

              {displayedSource !== null && displayedSource.length > 0 && (
                <div className="theme-css__summary-block">
                  <h5 className="theme-css__summary-heading">
                    {t('themeCss.approval.originalCssTitle')}
                  </h5>
                  <pre className="theme-css-approval__source" data-testid="theme-css-approval-source">
                    <code>{revealHiddenChars(displayedSource)}</code>
                  </pre>
                </div>
              )}

              <ThemeCssPreviewFrame
                filteredCss={checkResult.filtered_css ?? ''}
                testId="theme-css-approval-preview"
              />
            </>
          )}
        </div>

        <div className="theme-css-approval__actions">
          <button
            ref={cancelBtnRef}
            type="button"
            className="button button--quiet"
            disabled={approving}
            data-testid="theme-css-approval-cancel"
            onClick={onClose}
          >
            {t('themeCss.approval.cancel')}
          </button>
          <button
            type="button"
            className="button button--primary"
            disabled={!canApprove}
            data-testid="theme-css-approval-confirm"
            onClick={() => void handleApprove()}
          >
            {approving ? t('themeCss.approval.approving') : t('themeCss.approval.approve')}
          </button>
        </div>
      </ProtectedSurface>
    </div>
  )

  return typeof document !== 'undefined' && document.body ? createPortal(content, document.body) : content
}
