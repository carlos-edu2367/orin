import { useMemo, useState } from 'react'
import type { ExperienceMode } from '../../../api/auth'
import { createBrowserApiClient, type ApiClient } from '../../../api/client'
import {
  useTheme,
  type ThemeAccent,
  type ThemeGlassIntensity,
  type ThemeMode,
} from '../../../app/ThemeContext'
import { useUserPreferences } from '../../../app/UserPreferencesContext'
import {
  LANGUAGE_PRESETS,
  MAX_PREFERRED_LANGUAGE_LENGTH,
  useI18n,
  type TranslationKey,
  type UiLocale,
} from '../../../i18n'
import { AboutSection } from '../AboutSection'
import { BackgroundSection } from '../BackgroundSection'
import { RuntimeSettingsPage } from '../RuntimeSettingsPage'
import { SettingsAccordion } from './SettingsAccordion'

export type SettingsHubSectionProps = {
  client?: ApiClient
  highlightedAnchor?: string | null
  accordionSignals?: Readonly<Record<string, number>>
  expandedAccordions?: ReadonlySet<string>
}

const THEME_MODES: ReadonlyArray<{ id: ThemeMode; labelKey: TranslationKey }> = [
  { id: 'dark', labelKey: 'settings.general.themes.dark' },
  { id: 'carbon', labelKey: 'settings.general.themes.carbon' },
  { id: 'midnight', labelKey: 'settings.general.themes.midnight' },
  { id: 'forest', labelKey: 'settings.general.themes.forest' },
  { id: 'light', labelKey: 'settings.general.themes.light' },
  { id: 'system', labelKey: 'common.status.auto' },
]

const THEME_ACCENTS: ReadonlyArray<{ id: ThemeAccent; labelKey: TranslationKey }> = [
  { id: 'violet', labelKey: 'settings.general.accents.violet' },
  { id: 'sapphire', labelKey: 'settings.general.accents.sapphire' },
  { id: 'emerald', labelKey: 'settings.general.accents.emerald' },
  { id: 'amber', labelKey: 'settings.general.accents.amber' },
  { id: 'rose', labelKey: 'settings.general.accents.rose' },
  { id: 'mono', labelKey: 'settings.general.accents.mono' },
]

const GLASS_LEVELS: ReadonlyArray<{ id: ThemeGlassIntensity; labelKey: TranslationKey }> = [
  { id: 'subtle', labelKey: 'settings.general.glass.subtle' },
  { id: 'standard', labelKey: 'settings.general.glass.standard' },
  { id: 'vivid', labelKey: 'settings.general.glass.vivid' },
]

const EXPERIENCE_MODES: ReadonlyArray<{
  id: ExperienceMode
  labelKey: TranslationKey
  descriptionKey: TranslationKey
}> = [
  {
    id: 'auto',
    labelKey: 'common.experience.auto',
    descriptionKey: 'common.experience.autoDescription',
  },
  {
    id: 'standard',
    labelKey: 'common.experience.standard',
    descriptionKey: 'common.experience.standardDescription',
  },
  {
    id: 'developer',
    labelKey: 'common.experience.developer',
    descriptionKey: 'common.experience.developerDescription',
  },
]

const UI_LOCALES: ReadonlyArray<{ id: UiLocale; labelKey: TranslationKey }> = [
  { id: 'en', labelKey: 'common.language.english' },
  { id: 'pt-BR', labelKey: 'common.language.portugueseBrazil' },
]

const CUSTOM_LANGUAGE_VALUE = '__custom__'

export function GeneralHub({
  client,
  highlightedAnchor,
  accordionSignals,
  expandedAccordions,
}: SettingsHubSectionProps) {
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const { t, locale, setLocale } = useI18n()
  const {
    preferredLanguage,
    experienceMode,
    resolvedExperienceMode,
    updateUserPreferences,
  } = useUserPreferences()
  const {
    mode,
    accent,
    ambient,
    reduceMotion,
    glassIntensity,
    setMode,
    setAccent,
    setAmbient,
    setReduceMotion,
    setGlassIntensity,
  } = useTheme()

  const isPresetLanguage = LANGUAGE_PRESETS.some((preset) => preset.code === preferredLanguage)
  const [customMode, setCustomMode] = useState(!isPresetLanguage)
  const [customLanguageInput, setCustomLanguageInput] = useState(
    isPresetLanguage ? '' : preferredLanguage,
  )

  const selectValue = customMode || !isPresetLanguage ? CUSTOM_LANGUAGE_VALUE : preferredLanguage

  function handleUiLocaleChange(nextLocale: UiLocale) {
    setLocale(nextLocale, { persist: true })
    void updateUserPreferences({ uiLocale: nextLocale })
  }

  function handlePreferredLanguageSelect(value: string) {
    if (value === CUSTOM_LANGUAGE_VALUE) {
      setCustomMode(true)
      return
    }
    setCustomMode(false)
    setCustomLanguageInput('')
    void updateUserPreferences({ preferredLanguage: value })
  }

  function handleSaveCustomLanguage() {
    const trimmed = customLanguageInput.trim()
    if (!trimmed) return
    void updateUserPreferences({ preferredLanguage: trimmed })
  }

  return (
    <div className="unified-hub" data-testid="settings-hub-general">
      <section
        id="section-appearance"
        className={`unified-hub__card orin-glass-card${highlightedAnchor === 'appearance' ? ' is-highlighted' : ''}`}
        aria-labelledby="general-appearance-heading"
      >
        <div className="unified-hub__card-head">
          <h3 id="general-appearance-heading">{t('settings.general.appearanceTitle')}</h3>
          <p>{t('settings.general.appearanceDescription')}</p>
        </div>

        <div className="unified-hub__group">
          <span className="unified-hub__label">{t('settings.general.themeLabel')}</span>
          <div className="unified-hub__theme-grid">
            {THEME_MODES.map((item) => {
              const active = mode === item.id
              return (
                <button
                  key={item.id}
                  type="button"
                  data-testid={`theme-mode-${item.id}`}
                  aria-pressed={active}
                  className={`unified-hub__choice-card${active ? ' is-active' : ''}`}
                  onClick={() => setMode(item.id)}
                >
                  <span className={`preferences-theme-card__preview is-${item.id}`} aria-hidden="true">
                    <span className="preferences-theme-card__preview-rail" />
                    <span className="preferences-theme-card__preview-canvas" />
                  </span>
                  <span className="unified-hub__choice-title">{t(item.labelKey)}</span>
                </button>
              )
            })}
          </div>
        </div>

        <div className="unified-hub__group">
          <span className="unified-hub__label">{t('settings.general.accentLabel')}</span>
          <div className="preferences-accent-list" role="group" aria-label={t('settings.general.accentLabel')}>
            {THEME_ACCENTS.map((accentOption) => {
              const active = accent === accentOption.id
              const label = t(accentOption.labelKey)
              return (
                <button
                  key={accentOption.id}
                  type="button"
                  data-testid={`theme-accent-${accentOption.id}`}
                  aria-pressed={active}
                  aria-label={label}
                  title={label}
                  className={`preferences-accent-swatch is-${accentOption.id}${active ? ' is-active' : ''}`}
                  onClick={() => setAccent(accentOption.id)}
                >
                  <span
                    className={`preferences-accent-swatch__dot is-${accentOption.id}`}
                    aria-hidden="true"
                  />
                  <span>{label}</span>
                </button>
              )
            })}
          </div>
        </div>

        <div className="unified-hub__group">
          <span className="unified-hub__label">{t('settings.general.glassIntensityLabel')}</span>
          <p className="unified-hub__hint">{t('settings.general.glassIntensityDescription')}</p>
          <div className="unified-hub__segmented" role="group" aria-label={t('settings.general.glassIntensityLabel')}>
            {GLASS_LEVELS.map((level) => {
              const active = glassIntensity === level.id
              return (
                <button
                  key={level.id}
                  type="button"
                  data-testid={`theme-glass-${level.id}`}
                  aria-pressed={active}
                  className={`unified-hub__segmented-btn${active ? ' is-active' : ''}`}
                  onClick={() => setGlassIntensity(level.id)}
                >
                  {t(level.labelKey)}
                </button>
              )
            })}
          </div>
        </div>

        <div className="unified-hub__switches">
          <button
            type="button"
            role="switch"
            aria-checked={ambient === 'on'}
            data-testid="theme-ambient-toggle"
            className={`preferences-ambient-toggle${ambient === 'on' ? ' is-active' : ''}`}
            onClick={() => setAmbient(ambient === 'on' ? 'off' : 'on')}
          >
            <div className="preferences-ambient-toggle__copy">
              <strong>{t('settings.general.ambientLabel')}</strong>
              <small>{t('settings.general.ambientDescription')}</small>
            </div>
            <span className="preferences-ambient-toggle__pill" aria-hidden="true">
              <span className="preferences-ambient-toggle__thumb" />
            </span>
          </button>

          <button
            type="button"
            role="switch"
            aria-checked={reduceMotion}
            data-testid="theme-reduce-motion-toggle"
            className={`preferences-ambient-toggle${reduceMotion ? ' is-active' : ''}`}
            onClick={() => setReduceMotion(!reduceMotion)}
          >
            <div className="preferences-ambient-toggle__copy">
              <strong>{t('settings.general.reduceMotionLabel')}</strong>
              <small>{t('settings.general.reduceMotionDescription')}</small>
            </div>
            <span className="preferences-ambient-toggle__pill" aria-hidden="true">
              <span className="preferences-ambient-toggle__thumb" />
            </span>
          </button>
        </div>
      </section>

      <section
        id="section-language"
        className={`unified-hub__card orin-glass-card${highlightedAnchor === 'language' ? ' is-highlighted' : ''}`}
        aria-labelledby="general-language-heading"
      >
        <div className="unified-hub__card-head">
          <h3 id="general-language-heading">{t('settings.general.languageTitle')}</h3>
          <p>{t('settings.general.languageDescription')}</p>
        </div>

        <div className="unified-hub__group">
          <span className="unified-hub__label">{t('common.language.uiLabel')}</span>
          <p className="unified-hub__hint">{t('common.language.uiDescription')}</p>
          <div
            className="unified-hub__segmented"
            role="group"
            aria-label={t('common.language.uiLabel')}
          >
            {UI_LOCALES.map((item) => {
              const active = locale === item.id
              return (
                <button
                  key={item.id}
                  type="button"
                  data-testid={`settings-ui-locale-${item.id}`}
                  aria-pressed={active}
                  className={`unified-hub__segmented-btn${active ? ' is-active' : ''}`}
                  onClick={() => handleUiLocaleChange(item.id)}
                >
                  {t(item.labelKey)}
                </button>
              )
            })}
          </div>
        </div>

        <div className="unified-hub__group">
          <label className="unified-hub__label" htmlFor="settings-preferred-language-select">
            {t('common.language.responseLabel')}
          </label>
          <p className="unified-hub__hint">{t('common.language.responseDescription')}</p>
          <select
            id="settings-preferred-language-select"
            data-testid="settings-preferred-language"
            className="unified-hub__select"
            value={selectValue}
            onChange={(event) => handlePreferredLanguageSelect(event.target.value)}
          >
            {LANGUAGE_PRESETS.map((preset) => (
              <option key={preset.code} value={preset.code}>
                {preset.code === 'auto'
                  ? t('common.language.autoMatch')
                  : `${preset.nativeLabel} (${preset.code})`}
              </option>
            ))}
            <option value={CUSTOM_LANGUAGE_VALUE}>{t('common.status.custom')}</option>
          </select>

          {selectValue === CUSTOM_LANGUAGE_VALUE && (
            <div className="unified-hub__inline-input">
              <input
                type="text"
                data-testid="settings-preferred-language-custom"
                className="unified-hub__input"
                maxLength={MAX_PREFERRED_LANGUAGE_LENGTH}
                value={customLanguageInput}
                placeholder={t('common.language.customPlaceholder')}
                aria-label={t('common.language.responseLabel')}
                onChange={(event) => setCustomLanguageInput(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter') {
                    event.preventDefault()
                    handleSaveCustomLanguage()
                  }
                }}
              />
              <button
                type="button"
                className="button button--primary"
                data-testid="settings-preferred-language-save"
                onClick={handleSaveCustomLanguage}
              >
                {t('common.actions.save')}
              </button>
            </div>
          )}
          <p className="unified-hub__hint">{t('common.language.customHint')}</p>
        </div>
      </section>

      <section
        id="section-experience"
        className={`unified-hub__card orin-glass-card${highlightedAnchor === 'experience' ? ' is-highlighted' : ''}`}
        aria-labelledby="general-experience-heading"
      >
        <div className="unified-hub__card-head">
          <h3 id="general-experience-heading">{t('settings.general.experienceTitle')}</h3>
          <p>{t('settings.general.experienceDescription')}</p>
        </div>

        <div className="unified-hub__experience-grid">
          {EXPERIENCE_MODES.map((item) => {
            const active = experienceMode === item.id
            return (
              <button
                key={item.id}
                type="button"
                data-testid={`settings-experience-mode-${item.id}`}
                aria-pressed={active}
                className={`unified-hub__choice-card unified-hub__choice-card--stacked${active ? ' is-active' : ''}`}
                onClick={() => void updateUserPreferences({ experienceMode: item.id })}
              >
                <strong className="unified-hub__choice-title">{t(item.labelKey)}</strong>
                <span className="unified-hub__choice-desc">{t(item.descriptionKey)}</span>
              </button>
            )
          })}
        </div>
        <p className="unified-hub__hint">{t('settings.general.experienceAutoNote')}</p>
      </section>

      <section
        id="section-runtime"
        className={`unified-hub__section${highlightedAnchor === 'runtime' ? ' is-highlighted' : ''}`}
      >
        <SettingsAccordion
          id="runtime"
          title={t('settings.capabilities.runtimeSettings')}
          description={t('settings.capabilities.developerToolsDescription')}
          defaultOpen={resolvedExperienceMode === 'developer'}
          openSignal={accordionSignals?.runtime ?? 0}
          forceOpen={Boolean(expandedAccordions?.has('runtime'))}
          testId="accordion-runtime"
        >
          <RuntimeSettingsPage embedded client={apiClient} />
        </SettingsAccordion>
      </section>

      <section
        id="section-background"
        className={`unified-hub__section${highlightedAnchor === 'background' ? ' is-highlighted' : ''}`}
      >
        <BackgroundSection client={apiClient} />
      </section>

      <section
        id="section-about"
        className={`unified-hub__section${highlightedAnchor === 'about' ? ' is-highlighted' : ''}`}
      >
        <AboutSection client={apiClient} />
      </section>
    </div>
  )
}
