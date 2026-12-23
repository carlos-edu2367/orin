import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../../api/client'
import {
  checkThemeCss,
  getTheme,
  type ThemeCssCheckResponse,
  type ThemeDetail,
} from '../../../api/themes'
import { useI18n } from '../../../i18n'
import {
  ThemeCssApprovalDialog,
  ThemeCssCheckSummary,
  ThemeCssPreviewFrame,
} from '../css'
import '../css/themeCss.css'
import { subscribeThemeListChanged, type ThemeDraftSnapshot, type ThemeDraftStore } from './contract'

export const DEFAULT_CSS_CHECK_DEBOUNCE_MS = 350
export const MAX_THEME_CSS_BYTES = 131_072

export interface ThemeCssTabProps {
  readonly store: ThemeDraftStore
  readonly snapshot: ThemeDraftSnapshot
  readonly client?: ApiClient
  readonly checkDebounceMs?: number
  /** The person closed the review without approving, so saving the same CSS must not ask again. */
  readonly onReviewDismissed?: (cssSha256: string) => void
}

function utf8ByteLength(text: string): number {
  return new TextEncoder().encode(text).byteLength
}

function formatByteSize(bytes: number): string {
  if (bytes >= 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`
  }
  return `${bytes} B`
}

export function ThemeCssTab({
  store,
  snapshot,
  client: providedClient,
  checkDebounceMs = DEFAULT_CSS_CHECK_DEBOUNCE_MS,
  onReviewDismissed,
}: ThemeCssTabProps) {
  const { t } = useI18n()
  const textareaId = useId()
  const client = useMemo(() => providedClient ?? createBrowserApiClient(), [providedClient])

  const [serverDetail, setServerDetail] = useState<ThemeDetail | null>(null)
  const [detailRefreshNonce, setDetailRefreshNonce] = useState(0)
  const [checkResult, setCheckResult] = useState<ThemeCssCheckResponse | null>(null)
  const [checking, setChecking] = useState(false)
  const [checkError, setCheckError] = useState(false)
  const [approvalOpen, setApprovalOpen] = useState(false)
  const [approvalTrigger, setApprovalTrigger] = useState<HTMLElement | null>(null)

  const checkSeqRef = useRef(0)
  const checkControllerRef = useRef<AbortController | null>(null)
  const prevDirtyRef = useRef(snapshot.dirty)

  const cssBytes = useMemo(() => utf8ByteLength(snapshot.css), [snapshot.css])
  const overLimit = cssBytes > MAX_THEME_CSS_BYTES

  useEffect(() => {
    const controller = new AbortController()
    void getTheme(client, snapshot.themeId, controller.signal)
      .then((detail) => {
        if (!controller.signal.aborted) {
          setServerDetail(detail)
        }
      })
      .catch(() => {
        // Ignore transient load error; tab remains usable
      })
    return () => {
      controller.abort()
    }
  }, [client, detailRefreshNonce, snapshot.themeId])

  useEffect(() => {
    return subscribeThemeListChanged(() => {
      setDetailRefreshNonce((n) => n + 1)
    })
  }, [])

  // Refresh server CSS status whenever a draft finishes publishing or is discarded
  useEffect(() => {
    if (prevDirtyRef.current && !snapshot.dirty) {
      const controller = new AbortController()
      void getTheme(client, snapshot.themeId, controller.signal)
        .then((detail) => {
          if (!controller.signal.aborted) {
            setServerDetail(detail)
          }
        })
        .catch(() => {
          // Ignore transient load error
        })
      prevDirtyRef.current = snapshot.dirty
      return () => controller.abort()
    }
    prevDirtyRef.current = snapshot.dirty
    return undefined
  }, [client, snapshot.dirty, snapshot.themeId])

  const runCheck = useCallback(
    async (mode: { kind: 'inline'; css: string } | { kind: 'published' }) => {
      checkControllerRef.current?.abort()
      const controller = new AbortController()
      checkControllerRef.current = controller
      const seq = ++checkSeqRef.current

      setChecking(true)
      setCheckError(false)

      try {
        const input = mode.kind === 'inline' ? { css: mode.css } : {}
        const result = await checkThemeCss(client, snapshot.themeId, input, controller.signal)
        if (controller.signal.aborted || seq !== checkSeqRef.current) return
        setCheckResult(result)
      } catch (error) {
        if (controller.signal.aborted || seq !== checkSeqRef.current) return
        if (error instanceof DOMException && error.name === 'AbortError') return
        setCheckError(true)
      } finally {
        if (!controller.signal.aborted && seq === checkSeqRef.current) {
          setChecking(false)
        }
      }
    },
    [client, snapshot.themeId],
  )

  const shouldCheckPublishedPending =
    !snapshot.dirty && snapshot.css.trim().length === 0 && serverDetail?.css === 'pending'
  const hasCheckTarget = snapshot.css.trim().length > 0 || shouldCheckPublishedPending

  useEffect(() => {
    if (!hasCheckTarget) {
      checkControllerRef.current?.abort()
      checkSeqRef.current += 1
      return undefined
    }

    const mode = shouldCheckPublishedPending
      ? ({ kind: 'published' } as const)
      : ({ kind: 'inline', css: snapshot.css } as const)

    const timer = setTimeout(() => {
      void runCheck(mode)
    }, checkDebounceMs)

    return () => {
      clearTimeout(timer)
      checkControllerRef.current?.abort()
    }
  }, [checkDebounceMs, hasCheckTarget, runCheck, shouldCheckPublishedPending, snapshot.css])

  useEffect(() => {
    return () => {
      checkControllerRef.current?.abort()
    }
  }, [])

  const visibleCheckResult = hasCheckTarget ? checkResult : null
  const visibleChecking = hasCheckTarget ? checking : false
  const visibleCheckError = hasCheckTarget ? checkError : false

  function handleCssChange(nextValue: string) {
    store.updateCss(nextValue)
  }

  const themeName = snapshot.theme?.name || serverDetail?.name || snapshot.themeId
  const showPendingApprovalBanner = serverDetail?.css === 'pending'
  const showApprovedBanner = !snapshot.dirty && serverDetail?.css === 'approved'

  return (
    <div className="theme-editor__section-stack" data-testid="theme-editor-css-tab">
      <div className="theme-editor__card">
        <h4 className="theme-editor__group-title">{t('themeCss.tab.title')}</h4>

        {showPendingApprovalBanner && (
          <div
            className="theme-css__status-banner is-warn"
            role="status"
            data-testid="theme-editor-css-pending-notice"
          >
            <strong>{t('themeCss.tab.pendingTitle')}</strong>
            <p>{t('themeCss.tab.pendingDescription')}</p>
            <div className="theme-css__status-actions">
              <button
                type="button"
                className="button button--primary theme-editor__compact-btn"
                data-testid="theme-editor-css-review-btn"
                onClick={(event) => {
                  setApprovalTrigger(event.currentTarget)
                  setApprovalOpen(true)
                }}
              >
                {t('themeCss.tab.reviewAndApprove')}
              </button>
            </div>
          </div>
        )}

        {showApprovedBanner && (
          <div
            className="theme-css__status-banner is-ok"
            role="status"
            data-testid="theme-editor-css-approved-notice"
          >
            <p>{t('themeCss.tab.approvedNotice')}</p>
          </div>
        )}

        {!showPendingApprovalBanner && !showApprovedBanner && (
          <p className="theme-editor__notice" role="status" data-testid="theme-editor-css-pending-notice">
            {t('themeCss.tab.editingNotice')}
          </p>
        )}

        <div className="theme-editor__field-col">
          <label className="theme-editor__field-label" htmlFor={textareaId}>
            {t('themeCss.tab.label')}
          </label>
          <textarea
            id={textareaId}
            className="theme-editor__css-textarea"
            value={snapshot.css}
            placeholder={t('themeCss.tab.placeholder')}
            spellCheck={false}
            rows={10}
            data-testid="theme-editor-css-textarea"
            onChange={(e) => handleCssChange(e.target.value)}
          />
          <div className={overLimit ? 'theme-css__meta-row is-over-limit' : 'theme-css__meta-row'}>
            <span data-testid="theme-editor-css-bytes">
              {t('themeCss.tab.bytesCount', {
                bytes: formatByteSize(cssBytes),
                limit: formatByteSize(MAX_THEME_CSS_BYTES),
              })}
            </span>
            <span role="status" data-testid="theme-editor-css-check-status">
              {overLimit
                ? t('themeCss.tab.limitExceeded')
                : visibleChecking
                  ? t('themeCss.tab.checking')
                  : visibleCheckError
                    ? t('themeCss.tab.checkFailed')
                    : visibleCheckResult
                      ? visibleCheckResult.removed.length > 0
                        ? t('themeCss.tab.checkedIssues')
                        : t('themeCss.tab.checkedOk')
                      : t('themeCss.tab.emptyHint')}
            </span>
          </div>
        </div>

        {visibleCheckError && (
          <div className="theme-css__status-banner is-danger" role="alert" data-testid="theme-editor-css-check-error">
            <p>{t('themeCss.tab.checkFailed')}</p>
            <div className="theme-css__status-actions">
              <button
                type="button"
                className="button button--secondary theme-editor__compact-btn"
                data-testid="theme-editor-css-retry-check"
                onClick={() =>
                  void runCheck(
                    shouldCheckPublishedPending
                      ? { kind: 'published' }
                      : { kind: 'inline', css: snapshot.css },
                  )
                }
              >
                {t('themeCss.tab.retryCheck')}
              </button>
            </div>
          </div>
        )}

        {visibleCheckResult && (
          <>
            <ThemeCssCheckSummary result={visibleCheckResult} testIdPrefix="theme-editor-css" />
            <ThemeCssPreviewFrame
              filteredCss={visibleCheckResult.filtered_css ?? ''}
              testId="theme-editor-css-preview"
            />
          </>
        )}
      </div>

      {approvalOpen && (
        <ThemeCssApprovalDialog
          client={client}
          themeId={snapshot.themeId}
          themeName={themeName}
          returnFocusTo={approvalTrigger}
          onClose={() => {
            if (serverDetail?.css_sha256) onReviewDismissed?.(serverDetail.css_sha256)
            setApprovalOpen(false)
          }}
          onApproved={(approved) => {
            setServerDetail(approved)
            setApprovalOpen(false)
          }}
        />
      )}
    </div>
  )
}
