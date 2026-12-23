import { useState } from 'react'
import { OrinProtectedSeal, ProtectedSurface } from '../../../components/ProtectedSurface'
import { useI18n } from '../../../i18n'

export function ThemeStatesPreview() {
  const { t } = useI18n()
  const [expanded, setExpanded] = useState(false)

  return (
    <section className="theme-editor__collapsible" data-testid="theme-editor-states-preview">
      <button
        type="button"
        className="unified-settings-accordion__trigger theme-editor__accordion-trigger"
        aria-expanded={expanded}
        data-testid="theme-editor-states-toggle"
        onClick={() => setExpanded((v) => !v)}
      >
        <span>{t('themeEditor.preview.title')}</span>
      </button>

      {expanded && (
        <div className="theme-editor__samples-body" data-testid="theme-editor-states-body">
          <div className="theme-editor__sample-row">
            <button type="button" className="button button--secondary theme-editor__compact-btn">
              {t('themeEditor.preview.buttonNormal')}
            </button>
            <button type="button" className="button button--primary theme-editor__compact-btn">
              {t('themeEditor.preview.buttonPrimary')}
            </button>
            <button type="button" className="button button--quiet theme-editor__compact-btn" disabled>
              {t('themeEditor.preview.buttonDisabled')}
            </button>
          </div>

          <div className="theme-editor__sample-bubbles">
            <div className="bubble bubble--user theme-editor__sample-bubble">
              {t('themeEditor.preview.bubbleUser')}
            </div>
            <div className="bubble bubble--assistant theme-editor__sample-bubble">
              {t('themeEditor.preview.bubbleAssistant')}
            </div>
          </div>

          <div className="markdown-code-block theme-editor__sample-code">
            <div className="markdown-code-block__header">
              <span>{t('themeEditor.preview.codeLabel')}</span>
            </div>
            <pre className="theme-editor__sample-pre">
              <code>{'const theme = "orin";'}</code>
            </pre>
          </div>

          <div className="theme-editor__sample-error" role="status">
            {t('themeEditor.preview.errorSample')}
          </div>

          <ProtectedSurface
            as="div"
            className="approval-card theme-editor__sample-protected"
            data-testid="theme-editor-sample-protected"
          >
            <OrinProtectedSeal />
            <strong className="theme-editor__sample-protected-title">
              {t('themeEditor.preview.protectedTitle')}
            </strong>
            <p className="theme-editor__sample-protected-body">
              {t('themeEditor.preview.protectedBody')}
            </p>
            <div className="theme-editor__sample-row">
              <button type="button" className="approval-card__submit" tabIndex={-1}>
                {t('themeEditor.preview.protectedApprove')}
              </button>
              <button type="button" className="approval-card__decline" tabIndex={-1}>
                {t('themeEditor.preview.protectedDecline')}
              </button>
            </div>
          </ProtectedSurface>

          <div className="theme-editor__sample-fields">
            <input
              type="text"
              className="theme-editor__text-input"
              readOnly
              value={t('themeEditor.preview.fieldPlaceholder')}
              aria-label={t('themeEditor.preview.fieldPlaceholder')}
            />
            <input
              type="text"
              className="theme-editor__text-input"
              disabled
              value={t('themeEditor.preview.fieldDisabled')}
              aria-label={t('themeEditor.preview.fieldDisabled')}
            />
          </div>
        </div>
      )}
    </section>
  )
}
