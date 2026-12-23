import { useCallback, useEffect, useMemo, useRef } from 'react'
import { useTheme } from '../../../app/ThemeContext'
import { useI18n } from '../../../i18n'
import {
  PREVIEW_EMPTY_SRCDOC,
  populateCssPreviewDocument,
  type PreviewSampleLabels,
} from './previewIframe'

export interface ThemeCssPreviewFrameProps {
  /** Strictly server-filtered CSS from `POST /v1/themes/{id}/css/check`. */
  readonly filteredCss: string
  readonly testId?: string
}

export function ThemeCssPreviewFrame({
  filteredCss,
  testId = 'theme-css-preview-iframe',
}: ThemeCssPreviewFrameProps) {
  const { t } = useI18n()
  const { resolvedTheme, accent } = useTheme()
  const iframeRef = useRef<HTMLIFrameElement>(null)
  const variant: 'dark' | 'light' = resolvedTheme === 'light' ? 'light' : 'dark'

  const labels = useMemo<PreviewSampleLabels>(
    () => ({
      buttonNormal: t('themeCss.preview.buttonNormal'),
      buttonPrimary: t('themeCss.preview.buttonPrimary'),
      buttonDanger: t('themeCss.preview.buttonDanger'),
      buttonDisabled: t('themeCss.preview.buttonDisabled'),
      cardTitle: t('themeCss.preview.cardTitle'),
      cardBody: t('themeCss.preview.cardBody'),
      bubbleUser: t('themeCss.preview.bubbleUser'),
      bubbleAssistant: t('themeCss.preview.bubbleAssistant'),
      composerPlaceholder: t('themeCss.preview.composerPlaceholder'),
      toolCardTitle: t('themeCss.preview.toolCardTitle'),
      chipLabel: t('themeCss.preview.chipLabel'),
      protectedTitle: t('themeCss.preview.protectedTitle'),
      protectedBody: t('themeCss.preview.protectedBody'),
    }),
    [t],
  )

  const syncIframe = useCallback(() => {
    const iframe = iframeRef.current
    if (!iframe) return
    const doc = iframe.contentDocument
    if (!doc || !doc.body) return
    populateCssPreviewDocument(doc, {
      filteredCss,
      variant,
      accent,
      labels,
      parentDocument: typeof document !== 'undefined' ? document : null,
    })
  }, [accent, filteredCss, labels, variant])

  useEffect(() => {
    syncIframe()
  }, [syncIframe])

  return (
    <div className="theme-css__preview-wrap">
      <div className="theme-css__meta-row">
        <span className="theme-css__summary-heading">{t('themeCss.preview.title')}</span>
        <span>{t('themeCss.preview.hint')}</span>
      </div>
      <iframe
        ref={iframeRef}
        className="theme-css__preview-frame"
        title={t('themeCss.preview.iframeTitle')}
        sandbox="allow-same-origin"
        srcDoc={PREVIEW_EMPTY_SRCDOC}
        data-testid={testId}
        onLoad={syncIframe}
      />
    </div>
  )
}
