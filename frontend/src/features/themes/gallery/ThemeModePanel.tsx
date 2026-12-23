import type { ThemeRefs, ThemeSummary } from '../../../api/themes'
import { useI18n } from '../../../i18n'
import type { ThemeScope } from '../engine/types'
import { THEME_SCOPES, getScopeTranslationKey, isSelectableTheme } from './helpers'

export type ThemeModePanelProps = {
  themes: readonly ThemeSummary[]
  presets: readonly ThemeSummary[]
  refs: ThemeRefs
  useThemeLayout: boolean
  safeMode: boolean
  busy: boolean
  onChangeScope: (scope: ThemeScope, ref: string | null) => void
  onToggleLayout: (next: boolean) => void
}

export function ThemeModePanel({
  themes,
  presets,
  refs,
  useThemeLayout,
  safeMode,
  busy,
  onChangeScope,
  onToggleLayout,
}: ThemeModePanelProps) {
  const { t } = useI18n()
  const selectablePresets = presets.filter(isSelectableTheme)
  const selectableThemes = themes.filter(isSelectableTheme)

  return (
    <div className="theme-gallery__modes-panel" data-testid="theme-gallery-modes-panel">
      <div className="theme-gallery__subhead">
        <h4>{t('themeGallery.modesPanel.title')}</h4>
        <p className="unified-hub__hint">{t('themeGallery.modesPanel.description')}</p>
      </div>

      <div className="theme-gallery__modes-grid">
        {THEME_SCOPES.map((scope) => {
          const scopeLabel = t(getScopeTranslationKey(scope))
          const currentValue = refs[scope] ?? ''
          const selectId = `theme-mode-select-${scope}`
          const defaultLabel =
            scope === 'general'
              ? t('themeGallery.modesPanel.builtinOption')
              : t('themeGallery.modesPanel.inheritOption')
          const hasUnknownCurrent =
            Boolean(currentValue) &&
            !selectableThemes.some((item) => item.ref === currentValue) &&
            !selectablePresets.some((item) => item.ref === currentValue)

          return (
            <div key={scope} className="theme-gallery__mode-field">
              <label className="unified-hub__label" htmlFor={selectId}>
                {scopeLabel}
              </label>
              <select
                id={selectId}
                data-testid={`theme-mode-select-${scope}`}
                className="unified-hub__select"
                aria-label={t('themeGallery.modesPanel.scopeLabel', { scope: scopeLabel })}
                value={currentValue}
                disabled={busy}
                onChange={(event) => {
                  const val = event.target.value
                  onChangeScope(scope, val === '' ? null : val)
                }}
              >
                <option value="">{defaultLabel}</option>
                {hasUnknownCurrent && (
                  <option value={currentValue}>
                    {themes.find((item) => item.ref === currentValue)?.name || t('themeGallery.modesPanel.unavailableOption')}
                  </option>
                )}
                {selectablePresets.length > 0 && (
                  <optgroup label={t('themeGallery.groups.examplesTitle')}>
                    {selectablePresets.map((preset) => (
                      <option key={preset.ref} value={preset.ref}>
                        {preset.name}
                      </option>
                    ))}
                  </optgroup>
                )}
                {selectableThemes.length > 0 && (
                  <optgroup label={t('themeGallery.groups.mineTitle')}>
                    {selectableThemes.map((item) => (
                      <option key={item.ref} value={item.ref}>
                        {item.name}
                      </option>
                    ))}
                  </optgroup>
                )}
              </select>
            </div>
          )
        })}
      </div>

      <button
        type="button"
        role="switch"
        aria-checked={useThemeLayout}
        data-testid="theme-use-layout-toggle"
        className={`preferences-ambient-toggle${useThemeLayout ? ' is-active' : ''}`}
        disabled={busy || safeMode}
        onClick={() => onToggleLayout(!useThemeLayout)}
      >
        <div className="preferences-ambient-toggle__copy">
          <strong>{t('themeGallery.modesPanel.useLayoutLabel')}</strong>
          <small>{t('themeGallery.modesPanel.useLayoutDescription')}</small>
        </div>
        <span className="preferences-ambient-toggle__pill" aria-hidden="true">
          <span className="preferences-ambient-toggle__thumb" />
        </span>
      </button>
    </div>
  )
}
