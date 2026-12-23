import type { ThemeCssCheckResponse } from '../../../api/themes'
import { useI18n, type TranslationKey } from '../../../i18n'
import type { ThemePartName } from '../engine/types'
import { revealHiddenChars } from './visibleControls'

const PART_LABEL_KEYS: Readonly<Record<ThemePartName, TranslationKey>> = {
  app: 'themeCss.parts.app',
  sidebar: 'themeCss.parts.sidebar',
  header: 'themeCss.parts.header',
  composer: 'themeCss.parts.composer',
  button: 'themeCss.parts.button',
  'button-primary': 'themeCss.parts.button-primary',
  'icon-button': 'themeCss.parts.icon-button',
  tab: 'themeCss.parts.tab',
  chip: 'themeCss.parts.chip',
  badge: 'themeCss.parts.badge',
  card: 'themeCss.parts.card',
  field: 'themeCss.parts.field',
  modal: 'themeCss.parts.modal',
  popover: 'themeCss.parts.popover',
  'bubble-user': 'themeCss.parts.bubble-user',
  'bubble-assistant': 'themeCss.parts.bubble-assistant',
  'code-block': 'themeCss.parts.code-block',
  'tool-card': 'themeCss.parts.tool-card',
}

export interface ThemeCssCheckSummaryProps {
  readonly result: ThemeCssCheckResponse
  readonly testIdPrefix?: string
}

export function ThemeCssCheckSummary({
  result,
  testIdPrefix = 'theme-css',
}: ThemeCssCheckSummaryProps) {
  const { t } = useI18n()

  function formatPartName(part: string): string {
    const key = PART_LABEL_KEYS[part as ThemePartName]
    return key ? t(key) : part
  }

  return (
    <div className="theme-css__summary" data-testid={`${testIdPrefix}-summary`}>
      <p className="theme-css__empty-note" data-testid={`${testIdPrefix}-totals`}>
        {t('themeCss.summary.totalsSummary', {
          kept: String(result.totals.rules_out),
          removed: String(result.removed.length),
        })}
      </p>

      {result.referenced_assets.length > 0 && (
        <p className="theme-css__empty-note" data-testid={`${testIdPrefix}-assets-count`}>
          {t('themeCss.summary.assetsReferenced', {
            count: String(result.referenced_assets.length),
          })}
        </p>
      )}

      <div className="theme-css__summary-block">
        <h5 className="theme-css__summary-heading">{t('themeCss.summary.affectedPartsTitle')}</h5>
        {result.affected_parts.length > 0 ? (
          <ul className="theme-css__parts-list" data-testid={`${testIdPrefix}-affected-parts`}>
            {result.affected_parts.map((part) => (
              <li key={part} className="theme-css__part-chip" data-part={part}>
                {formatPartName(part)}
              </li>
            ))}
          </ul>
        ) : (
          <p className="theme-css__empty-note" data-testid={`${testIdPrefix}-no-parts`}>
            {t('themeCss.summary.noAffectedParts')}
          </p>
        )}
      </div>

      <div className="theme-css__summary-block">
        <h5 className="theme-css__summary-heading">
          {t('themeCss.summary.removedTitle', { count: String(result.removed.length) })}
        </h5>
        {result.removed.length > 0 ? (
          <ul className="theme-css__removed-list" data-testid={`${testIdPrefix}-removed-list`}>
            {result.removed.map((item, idx) => (
              <li
                key={`${item.line}:${item.code}:${idx}`}
                className="theme-css__removed-item"
                data-testid={`${testIdPrefix}-removed-item`}
              >
                <div className="theme-css__removed-head">
                  <span className="theme-css__removed-line">
                    {t('themeCss.summary.lineLabel', { line: String(item.line) })}
                  </span>
                  {item.snippet && (
                    <code className="theme-css__removed-snippet">{revealHiddenChars(item.snippet)}</code>
                  )}
                </div>
                <span className="theme-css__removed-reason">{item.reason}</span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="theme-css__empty-note" data-testid={`${testIdPrefix}-no-removed`}>
            {t('themeCss.summary.noRemoved')}
          </p>
        )}
      </div>
    </div>
  )
}
