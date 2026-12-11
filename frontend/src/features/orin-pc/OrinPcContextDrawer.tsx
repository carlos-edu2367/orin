import { useCallback, useEffect, useState } from 'react'
import type { ApiClient } from '../../api/client'
import { getOrinPcContext, type OrinPcContextSnapshot } from '../../api/orinPc'
import { useI18n } from '../../i18n'

export type OrinPcContextDrawerProps = {
  open: boolean
  client: ApiClient
  contextSharing: boolean
  onClose: () => void
}

export function OrinPcContextDrawer({
  open,
  client,
  contextSharing,
  onClose,
}: OrinPcContextDrawerProps) {
  const { t } = useI18n()
  const [snapshot, setSnapshot] = useState<OrinPcContextSnapshot | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const refresh = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setError(null)
    try {
      const next = await getOrinPcContext(client, signal)
      if (!signal?.aborted) {
        setSnapshot(next)
      }
    } catch {
      if (!signal?.aborted) {
        setError(t('orinPc.contextPanel.loadError'))
      }
    } finally {
      if (!signal?.aborted) {
        setLoading(false)
      }
    }
  }, [client, t])

  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    void getOrinPcContext(client, controller.signal)
      .then((next) => {
        if (!controller.signal.aborted) {
          setSnapshot(next)
          setError(null)
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setError(t('orinPc.contextPanel.loadError'))
        }
      })
    return () => controller.abort()
  }, [client, open, t])

  if (!open) return null

  return (
    <section
      className="orin-pc-context-drawer"
      data-testid="orin-pc-context-drawer"
      aria-label={t('orinPc.contextPanel.title')}
    >
      <header className="orin-pc-context-drawer__header">
        <div className="orin-pc-context-drawer__heading">
          <h3 className="orin-pc-context-drawer__title">{t('orinPc.contextPanel.title')}</h3>
          {snapshot?.captured_at && (
            <span className="orin-pc-context-drawer__time">
              {t('orinPc.contextPanel.capturedAt', { time: snapshot.captured_at })}
            </span>
          )}
        </div>
        <div className="orin-pc-context-drawer__actions">
          <button
            type="button"
            className="orin-pc-btn orin-pc-btn--ghost orin-pc-btn--sm"
            disabled={loading}
            data-testid="orin-pc-context-refresh"
            onClick={() => void refresh()}
          >
            {t('orinPc.controls.refreshContext')}
          </button>
          <button
            type="button"
            className="orin-pc-icon-btn"
            aria-label={t('common.actions.close')}
            onClick={onClose}
          >
            <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
              <path d="M4 4l8 8M12 4l-8 8" strokeLinecap="round" />
            </svg>
          </button>
        </div>
      </header>

      {!contextSharing && (
        <p className="orin-pc-context-drawer__paused" role="status">
          {t('orinPc.contextPanel.pausedNotice')}
        </p>
      )}

      <div className="orin-pc-context-drawer__body">
        {loading && !snapshot && (
          <p className="orin-pc-context-drawer__empty">{t('common.status.loading')}</p>
        )}
        {error && (
          <p className="orin-pc-field-error" role="alert">{error}</p>
        )}
        {!loading && !error && !snapshot && (
          <p className="orin-pc-context-drawer__empty">{t('orinPc.contextPanel.empty')}</p>
        )}
        {snapshot && (
          <dl className="orin-pc-context-grid">
            <div className="orin-pc-context-item">
              <dt>{t('orinPc.contextPanel.activeWindow')}</dt>
              <dd>
                {snapshot.active_window
                  ? `${snapshot.active_window.title}${snapshot.active_window.app ? ` (${snapshot.active_window.app})` : ''}`
                  : t('orinPc.contextPanel.none')}
              </dd>
            </div>
            <div className="orin-pc-context-item">
              <dt>{t('orinPc.contextPanel.selection')}</dt>
              <dd className="orin-pc-context-mono">
                {snapshot.selection || t('orinPc.contextPanel.none')}
              </dd>
            </div>
            <div className="orin-pc-context-item">
              <dt>{t('orinPc.contextPanel.editor')}</dt>
              <dd>
                {snapshot.editor
                  ? `${snapshot.editor.file}${snapshot.editor.cursor ? `:${snapshot.editor.cursor.line}:${snapshot.editor.cursor.column}` : ''}`
                  : t('orinPc.contextPanel.none')}
              </dd>
            </div>
            <div className="orin-pc-context-item">
              <dt>{t('orinPc.contextPanel.browser')}</dt>
              <dd>
                {snapshot.browser
                  ? `${snapshot.browser.title || snapshot.browser.url}${snapshot.browser.url ? ` — ${snapshot.browser.url}` : ''}`
                  : t('orinPc.contextPanel.none')}
              </dd>
            </div>
            <div className="orin-pc-context-item orin-pc-context-item--full">
              <dt>{t('orinPc.contextPanel.terminal')}</dt>
              <dd>
                {snapshot.terminal?.tail ? (
                  <pre className="orin-pc-context-pre">{snapshot.terminal.tail}</pre>
                ) : (
                  t('orinPc.contextPanel.none')
                )}
              </dd>
            </div>
          </dl>
        )}
      </div>
    </section>
  )
}
